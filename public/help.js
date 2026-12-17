/* Help page: one thing at a time beside the topics - the questions asked
 * most, one topic's questions, or what the search found - and one answer
 * open at a time.
 *
 * An EXTERNAL file, not an inline <script>: the site's CSP is
 * `script-src 'self'` with no 'unsafe-inline'.
 *
 * Every answer is in the page as a <details> inside its topic. The questions
 * asked most and the search's hits are those same elements, moved into one
 * list for as long as it shows and put back in their places after - never a
 * copy, so an answer has one id and one link. Without this file the page is
 * every topic one under another, every link to an answer still working.
 */
(function () {
  'use strict';
  var box = document.getElementById('helpSearch');
  var list = document.getElementById('helpList');
  if (!box || !list) return;

  var body = document.body;
  var items = [].slice.call(document.querySelectorAll('.help-item'));
  var secs = [].slice.call(document.querySelectorAll('.help-sec'));
  var tocs = [].slice.call(document.querySelectorAll('[data-toc]'));
  var pick = document.getElementById('helpPick');
  var barH = document.getElementById('helpBarH');
  var clear = document.getElementById('helpClear');
  var clear2 = document.getElementById('helpClear2');
  var back = document.getElementById('helpBack');
  var more = document.getElementById('helpMore');
  var none = document.getElementById('helpNone');
  var faq = document.querySelector('.help-faq');
  var SHOWN = 6;

  // The questions asked most: the links the page lists without script.
  var popular = faq ? [].map.call(faq.querySelectorAll('a[href^="#"]'), function (a) {
    return a.getAttribute('href').slice(1);
  }) : [];

  // Letters as a search compares them: case and accents aside.
  function fold(s) {
    s = s.toLowerCase();
    return s.normalize ? s.normalize('NFD').replace(/[\u0300-\u036f]/g, '') : s;
  }

  var byId = {};
  items.forEach(function (el) {
    var sec = el.closest('.help-sec');
    var sum = el.querySelector('summary h3');
    var topic = el.querySelector('.help-q-topic');
    var ans = el.querySelector('.help-a');
    var text = '';
    if (ans) {
      var copy = ans.cloneNode(true);
      [].forEach.call(copy.querySelectorAll('.help-rel'), function (r) { r.remove(); });
      text = copy.textContent;
    }
    byId[el.id] = {
      el: el, sec: sec ? sec.id : '',
      title: fold(sum ? sum.textContent : ''),
      topic: fold(topic ? topic.textContent : ''),
      text: fold(text),
      home: document.createComment('') // where it goes back to
    };
    el.parentNode.insertBefore(byId[el.id].home, el);
  });

  body.classList.add('help-js');

  // One answer open at a time, wherever it is shown.
  items.forEach(function (el) {
    el.addEventListener('toggle', function () {
      if (!el.open) return;
      items.forEach(function (o) { if (o !== el && o.open) o.open = false; });
      if (window.history && history.replaceState) history.replaceState(null, '', '#' + el.id);
    });
  });

  var moved = [];
  function putBack() {
    moved.forEach(function (id) {
      var it = byId[id];
      it.home.parentNode.insertBefore(it.el, it.home.nextSibling);
      it.el.hidden = false;
    });
    moved = [];
    list.textContent = '';
  }
  function showList(ids, all) {
    putBack();
    ids.forEach(function (id, i) {
      var it = byId[id];
      if (!it) return;
      it.el.hidden = !all && i >= SHOWN;
      list.appendChild(it.el);
      moved.push(id);
    });
    more.hidden = all || ids.length <= SHOWN;
  }

  function view(name, topic) {
    body.classList.remove('hv-home', 'hv-topic', 'hv-search');
    body.classList.add('hv-' + name);
    secs.forEach(function (s) { s.classList.toggle('is-shown', name === 'topic' && s.id === topic); });
    tocs.forEach(function (a) {
      if (name === 'topic' && a.dataset.toc === topic) a.setAttribute('aria-current', 'location');
      else a.removeAttribute('aria-current');
    });
    if (pick) pick.value = name === 'topic' ? topic : '';
    back.hidden = name !== 'topic';
    clear2.hidden = name !== 'search';
    if (clear) clear.hidden = name !== 'search';
    if (name !== 'search') none.hidden = true;
  }

  function home() {
    view('home');
    barH.textContent = barH.dataset.home;
    showList(popular, true);
    more.hidden = true;
  }

  function topicView(k) {
    putBack();
    more.hidden = true;
    view('topic', k);
  }

  // The search: every word somewhere in the question or its answer; the
  // questions that hold them in their title first, then those of a topic
  // named by them, then the rest in the page's order.
  var all = false;
  function search(q) {
    var terms = fold(q.trim()).split(/\s+/).filter(Boolean);
    if (!terms.length) { home(); return; }
    view('search');
    var hits = [];
    items.forEach(function (el, i) {
      var it = byId[el.id];
      var hay = it.title + ' ' + it.text + ' ' + it.topic;
      if (!terms.every(function (w) { return hay.indexOf(w) !== -1; })) return;
      var score = 0;
      if (terms.every(function (w) { return it.title.indexOf(w) !== -1; })) score += 4;
      else if (terms.some(function (w) { return it.title.indexOf(w) !== -1; })) score += 2;
      if (terms.some(function (w) { return it.topic.indexOf(w) !== -1; })) score += 1;
      hits.push({ id: el.id, score: score, i: i });
    });
    hits.sort(function (a, b) { return b.score - a.score || a.i - b.i; });
    barH.textContent = hits.length === 1 && barH.dataset.hit ? barH.dataset.hit :
      barH.dataset.hits.replace('%n', hits.length);
    showList(hits.map(function (h) { return h.id; }), all);
    none.hidden = hits.length > 0;
    // One hit is the answer: open it.
    if (hits.length === 1) byId[hits[0].id].el.open = true;
  }

  box.addEventListener('input', function () { all = false; search(box.value); });
  box.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') { box.value = ''; home(); }
    if (e.key === 'Enter' && moved.length && body.classList.contains('hv-search')) {
      var first = byId[moved[0]].el;
      first.open = true;
      first.querySelector('summary').focus();
    }
  });
  function clearSearch() { box.value = ''; home(); box.focus(); }
  if (clear) clear.addEventListener('click', clearSearch);
  clear2.addEventListener('click', clearSearch);
  more.addEventListener('click', function () {
    all = true;
    moved.forEach(function (id) { byId[id].el.hidden = false; });
    more.hidden = true;
  });
  if (pick) {
    pick.addEventListener('change', function () {
      location.hash = pick.value ? pick.value : '';
      if (!pick.value) home();
    });
  }
  back.addEventListener('click', function (e) {
    e.preventDefault();
    if (window.history && history.pushState) history.pushState(null, '', location.pathname + location.search);
    home();
    window.scrollTo(0, 0);
  });

  // "/" focuses the box, the way search on a documentation site usually does.
  document.addEventListener('keydown', function (e) {
    if (e.key === '/' && document.activeElement !== box
        && !/^(INPUT|TEXTAREA|SELECT)$/.test((document.activeElement || {}).tagName || '')) {
      e.preventDefault();
      box.focus();
      box.select();
    }
  });

  // The topics were others before (1.6.4): an old link to one lands on the
  // topic its answers are in now. An answer's own id never changed.
  var MOVED = { tv: 'guide', more: 'cast', set: 'personal', local: 'library', tech: 'about' };

  // Where the address points: a topic, an answer (its topic, it open), or
  // nothing - the questions asked most. Anything else (#feedback) is not ours.
  function route(first) {
    var id = decodeURIComponent(location.hash.slice(1));
    if (MOVED[id]) {
      id = MOVED[id];
      if (window.history && history.replaceState) history.replaceState(null, '', '#' + id);
    }
    if (!id) { if (first || !box.value) home(); return false; }
    var el = document.getElementById(id);
    if (!el) { if (first) home(); return false; }
    if (box.value) box.value = '';
    if (el.classList.contains('help-sec')) {
      topicView(id);
      var top = document.querySelector('.help-main');
      if (top && !first) window.scrollTo(0, top.getBoundingClientRect().top + window.scrollY - 70);
      return true;
    }
    if (el.classList.contains('help-item') && byId[id]) {
      topicView(byId[id].sec);
      el.open = true;
      el.scrollIntoView({ block: 'start' });
      return true;
    }
    if (first) home();
    return false;
  }
  window.addEventListener('hashchange', function () { route(false); });
  // The box takes the keys on arrival, unless a link opened something - and
  // never on a phone, where it would open the keyboard over the page.
  var touch = window.matchMedia && matchMedia('(hover: none), (pointer: coarse)').matches;
  if (!route(true) && !touch) box.focus({ preventScroll: true });
})();
