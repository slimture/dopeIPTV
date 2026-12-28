/* /player/: what moves on it. Nothing is fetched, kept or sent. The page is
   whole without this file; with less motion asked for, nothing starts by
   itself, and what a button starts still runs - its numbers are the point. */
(function () {
  "use strict";
  var root = document.querySelector(".pv");
  if (!root) { return; }
  root.classList.add("pv-js");
  var calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var lang = root.getAttribute("lang") || "en";
  function all(q, el) { return [].slice.call((el || root).querySelectorAll(q)); }
  function num(n, d) {
    return n.toLocaleString(lang, {minimumFractionDigits: d, maximumFractionDigits: d});
  }
  // Runs once *el* is seen, and says when it is out of sight.
  function seen(el, fn, share) {
    if (!("IntersectionObserver" in window)) { fn(true); return; }
    new IntersectionObserver(function (es) { fn(es[es.length - 1].isIntersecting); },
      {threshold: share || 0.35}).observe(el);
  }
  function sun(tv, s) {
    var el = tv.querySelector(".pv-sun"), way = (s * 18) % 720;
    el.setAttribute("cx", String(way - 40));
    el.setAttribute("cy", String(190 - 110 * Math.sin(Math.PI * way / 720)));
  }

  /* -- pull the plug ------------------------------------------------------ */
  (function () {
    var box = document.getElementById("pv-demo"), tv = box.querySelector(".pv-tv");
    var fill = box.querySelector(".pv-meter .pv-bar i"), left = box.querySelector(".pv-left");
    var clock = box.querySelector(".pv-clock"), msg = box.querySelector(".pv-msg");
    var dots = box.querySelector(".pv-dots"), go = box.querySelector(".pv-go");
    var FULL = 10, TRIES = [0, 1, 3, 5, 7, 9, 11, 13];
    var reserve = FULL, played = 6, out = -1, away = 8, still = 0, tried = 0, last = 0, visible = true;
    TRIES.forEach(function () { dots.appendChild(document.createElement("i")); });
    function say(k, n, m) {
      var s = box.getAttribute("data-" + k).replace("%N%", n).replace("%M%", m);
      if (msg.textContent !== s) { msg.textContent = s; }
    }
    function draw() {
      sun(tv, played);
      var s = Math.floor(played);
      clock.textContent = Math.floor(s / 60) + ":" + ("0" + s % 60).slice(-2);
      fill.style.transform = "scaleX(" + Math.max(0, reserve / FULL) + ")";
      left.textContent = Math.ceil(reserve - 0.01) + " s";
      box.classList.toggle("is-low", reserve < 3);
      box.classList.toggle("is-still", out >= 0 && reserve <= 0);
    }
    function back(at) {
      out = -1;
      box.classList.remove("is-off");
      go.disabled = false;
      if (still > 0.2) { say("back2", num(at, 0), num(Math.round(still), 0)); } else { say("back", num(at, 0)); }
    }
    function step(now) {
      var dt = Math.min(0.1, (now - last) / 1000 || 0);
      last = now;
      if (visible || out >= 0) {
        if (out >= 0) {
          out += dt;
          while (tried < TRIES.length && out >= TRIES[tried]) {
            var ok = TRIES[tried] >= away;
            dots.children[tried].className = ok ? "is-ok" : "is-no";
            tried += 1;
            if (ok) { back(TRIES[tried - 1]); break; }
          }
        }
        if (out >= 0) {
          if (reserve > 0) { reserve = Math.max(0, reserve - dt); played += dt; if (reserve === 0) { say("empty"); } }
          else { still += dt; }
        } else {
          reserve = Math.min(FULL, reserve + 2.5 * dt);
          if (!calm || go.dataset.used) { played += dt; }
        }
        draw();
      }
      requestAnimationFrame(step);
    }
    go.addEventListener("click", function () {
      if (out >= 0) { return; }
      go.dataset.used = "1";
      out = 0; still = 0; tried = 0; reserve = FULL;
      all("i", dots).forEach(function (d) { d.className = ""; });
      box.classList.add("is-off");
      go.disabled = true;
      say("off");
    });
    all(".pv-pick button", box).forEach(function (b, _i, bs) {
      b.addEventListener("click", function () {
        if (out >= 0) { return; }
        away = Number(b.getAttribute("data-n"));
        bs.forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
      });
    });
    seen(box, function (on) { visible = on; }, 0.05);
    requestAnimationFrame(step);
  })();

  /* -- the two starts, in real time --------------------------------------- */
  (function () {
    var sec = document.getElementById("pv-race"), lanes = all(".pv-lane", sec), run = 0;
    var MOST = 9;
    function start() {
      var mine = run += 1, t0 = performance.now();
      lanes.forEach(function (l) { l.classList.add("is-running"); l.classList.remove("is-there"); });
      (function tick(now) {
        if (mine !== run) { return; }
        var t = Math.max(0, (now - t0) / 1000), on = false;
        lanes.forEach(function (l) {
          var s = Number(l.getAttribute("data-s")), at = Math.min(t, s);
          l.querySelector("b").textContent = num(at, 1) + " s";
          l.querySelector(".pv-bar i").style.transform = "scaleX(" + at / MOST + ")";
          if (t >= s) { l.classList.add("is-there"); sun(l, 4 + t - s); }
          on = on || t < MOST + 3;
        });
        if (on) { requestAnimationFrame(tick); } else { lanes.forEach(function (l) { l.classList.remove("is-running"); }); }
      })(t0);
    }
    lanes.forEach(function (l) {
      l.classList.add("is-there");
      l.querySelector(".pv-bar i").style.transform = "scaleX(" + Number(l.getAttribute("data-s")) / MOST + ")";
      sun(l, 8);
    });
    sec.querySelector(".pv-again").addEventListener("click", start);
    var been = calm;
    seen(sec.querySelector(".pv-two"), function (on) { if (on && !been) { been = true; start(); } }, 0.6);
  })();

  /* -- tiles that come in as they are seen --------------------------------- */
  all(".pv-tile, .pv-field").forEach(function (el) {
    seen(el, function (on) { if (on) { el.classList.add("is-in"); } }, 0.3);
  });

  /* -- computer or Apple --------------------------------------------------- */
  all("#pv-how .pv-seg button").forEach(function (b, _i, bs) {
    b.addEventListener("click", function () {
      root.setAttribute("data-dev", b.getAttribute("data-dev"));
      bs.forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
    });
  });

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
