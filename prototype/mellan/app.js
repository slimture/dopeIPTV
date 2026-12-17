const all = (s) => [...document.querySelectorAll(s)],
  one = (s) => document.querySelector(s);
all('img[data-photo]').forEach((x) => (x.src = photos[x.dataset.photo]));
all('a[href^="https"]').forEach((x) => {
  x.target = '_blank';
  x.rel = 'noopener noreferrer';
});
const nav = one('#meny'),
  menu = one('#toggle');
function showMenu(v) {
  nav.classList.toggle('open', v);
  menu.setAttribute('aria-expanded', v);
}
menu.onclick = () => showMenu(!nav.classList.contains('open'));
document.addEventListener('click', (e) => {
  if (!menu.contains(e.target)) showMenu(false);
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && nav.classList.contains('open')) {
    showMenu(false);
    menu.focus();
  }
});
const zoom = one('dialog');
all('.shot').forEach(
  (button) =>
    (button.onclick = () => {
      const x = button.querySelector('img'),
        y = zoom.querySelector('img');
      y.src = x.src;
      y.alt = x.alt;
      zoom.showModal();
    }),
);
zoom.onclick = (e) => {
  if (e.target !== zoom.querySelector('img')) zoom.close();
};
all('button[data-view]').forEach(
  (btn) =>
    (btn.onclick = () => {
      const group = btn.closest('.gallery,section'),
        shot = group.querySelector('.shot'),
        img = shot.querySelector('img');
      group
        .querySelectorAll('button[data-view]')
        .forEach((t) => t.setAttribute('aria-pressed', String(t === btn)));
      img.src = photos[btn.dataset.view];
      img.alt = btn.dataset.description;
      img.dataset.photo = btn.dataset.view;
      shot.setAttribute('aria-label', 'Förstora bild. ' + img.alt);
      if (btn.classList.contains('select'))
        one('#livecap').textContent = btn.querySelector('span span').textContent;
    }),
);
const query = one('#query');
const norm = (text) =>
  text
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .trim();
const ua = navigator.userAgent,
  ios = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1),
  android = /Android/.test(ua);
const os =
  ios || android
    ? ''
    : /Macintosh|Mac OS X/.test(ua)
      ? 'macOS'
      : /Windows/.test(ua)
        ? 'Windows'
        : /Linux/.test(ua)
          ? 'Linux'
          : '';
const primary = one('#primary');
if (os) {
  primary.querySelector('span').textContent = 'Ladda ner för ' + os;
  one('[data-platform="' + os + '"]').classList.add('current');
}
if (ios || android) {
  if (ios) {
    primary.href = '#apple';
    primary.querySelector('span').textContent = 'Se Apple-betan';
    primary.querySelector('svg').outerHTML = one('#glyphs svg:first-child').outerHTML;
    one('#trial').textContent = 'Betan har en väntelista. Inga kanalpaket ingår.';
    one('.hero .intro').textContent =
      'Titta med din egen tv-tjänst eller anslut till datorn hemma. Appen för iPhone, iPad och Apple TV är i beta.';
  } else {
    primary.href = '#hemserver';
    primary.querySelector('span').textContent = 'Utforska hemservern';
    primary.querySelector('svg').outerHTML = one('#glyphs svg:last-child').outerHTML;
    one('#trial').textContent = 'Datorappen finns för Linux, macOS och Windows.';
  }
  const a = one('.actions .plain');
  a.outerHTML = '<button class="plain" id="copy">Kopiera datorlänk</button>';
  one('#copy').onclick = async function () {
    try {
      await navigator.clipboard.writeText('https://dopeiptv.org/#download');
      this.textContent = 'Länken kopierad';
    } catch {
      window.prompt('Kopiera länken', 'https://dopeiptv.org/#download');
    }
  };
}
const lang = one('.langbox');
document.addEventListener('click', (e) => {
  if (!lang.contains(e.target)) lang.open = false;
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') lang.open = false;
});
const entries = all('.entry'),
  hitlist = one('#matches'),
  morehits = one('#morehits');
let hits = [],
  limit = 0;
function moreFeatures() {
  hitlist.append(...hits.slice(limit, limit + 6).map((el) => el.cloneNode(true)));
  limit += 6;
  morehits.hidden = hits.length <= limit;
}
query.oninput = () => {
  const q = norm(query.value);
  hits = entries.filter((item) =>
    norm(item.closest('details').querySelector('b').textContent + ' ' + item.textContent).includes(q),
  );
  one('#results').textContent = hits.length;
  one('.empty').hidden = !!hits.length;
  one('.catalog').hidden = !!q;
  hitlist.hidden = !q;
  limit = 0;
  hitlist.replaceChildren();
  if (q) moreFeatures();
  else morehits.hidden = true;
};
morehits.onclick = moreFeatures;
const questions = helpdata.flatMap((g) =>
  g.items.map((v) => ({
    ...v,
    group: g.id,
    name: g.name,
    body: norm(new DOMParser().parseFromString(v.a, 'text/html').body.textContent),
  })),
);
const common = ['start-demo', 'start-playlist', 'fix-stream', 'more-server', 'local-add', 'tv-epg'];
const search = one('#search'),
  answers = one('#answers'),
  subjects = one('#subjects');
const next = one('#next'),
  reset = one('#reset'),
  deskEl = one('#desk');
let group = '',
  shown = 0,
  found = [];
function add() {
  const end = shown + 6;
  for (const x of found.slice(shown, end)) {
    const el = document.createElement('details');
    el.name = 'answer';
    el.id = 'q-' + x.id;
    el.innerHTML =
      '<summary><span><small>' +
      x.name +
      '</small>' +
      x.q +
      '</span>' +
      '<svg width="18" height="18" viewBox="0 0 20 20" aria-hidden="true"><path d="M2 10h16M10 2v16" stroke="currentColor" stroke-width="1.5"/></svg>' +
      '</summary><div class="explain">' +
      x.a +
      '<a class="text" href="#help/' +
      x.id +
      '">Länk till svaret</a></div>';
    el.querySelectorAll('a[href^="https"]').forEach((a) => {
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
    });
    answers.append(el);
  }
  shown = end;
  next.hidden = found.length <= shown;
}
function findHelp(item = '') {
  let q = norm(search.value);
  const words =
    new Map([
      ['svart bild', 'bild'],
      ['ingen bild', 'bild'],
      ['latar', 'musik'],
      ['spola', 'spol'],
    ]).get(q) || q;
  const score = (x) =>
    words
      .split(/\s+/)
      .reduce((n, w) => (n === -1 ? -1 : norm(x.q).includes(w) ? n + 5 : x.body.includes(w) ? n + 1 : -1), 0);
  const rank = (x) =>
    score(x) +
    ((q === 'server' || q === 'hemserver') && x.group === 'server' ? (x.id === 'more-server' ? 20 : 8) : 0);
  found = item
    ? questions.filter((x) => x.id === item)
    : q
      ? questions.filter((x) => score(x) > 0).sort((a, b) => rank(b) - rank(a))
      : group
        ? questions.filter((x) => x.group === group)
        : common.map((id) => questions.find((x) => x.id === id));
  let heading = item
    ? 'Hjälpartikel'
    : q
      ? found.length + ' ' + (found.length === 1 ? 'träff' : 'träffar')
      : group
        ? helpdata.find((x) => x.id === group).name
        : 'Vanliga frågor';
  one('#title').textContent = heading;
  reset.hidden = !(q || item || group);
  reset.textContent = item ? 'Alla frågor' : 'Rensa';
  subjects
    .querySelectorAll('button')
    .forEach((b) => b.setAttribute('aria-pressed', String(group === b.dataset.g)));
  answers.replaceChildren();
  shown = 0;
  add();
  if (item && found.length) answers.firstElementChild.open = true;
  if (!found.length) answers.innerHTML = '<p>Prova ett kortare sökord eller välj ett ämne.</p>';
}
function clearHelp(g = '') {
  group = g;
  search.value = '';
  if (location.hash !== '#help') history.replaceState(null, '', '#help');
  findHelp();
}
helpdata.forEach((g) => {
  const btn = document.createElement('button');
  btn.dataset.g = g.id;
  btn.innerHTML = g.name + '<small>' + g.items.length + '</small>';
  btn.onclick = () => {
    clearHelp(group === g.id ? '' : g.id);
    if (innerWidth < 760) {
      subjects.classList.remove('expanded');
      one('#showtopics').setAttribute('aria-expanded', false);
      one('.answers').scrollIntoView();
    }
  };
  subjects.append(btn);
});
next.onclick = add;
reset.onclick = () => {
  clearHelp();
  search.focus();
};
one('#showtopics').onclick = () => {
  const show = subjects.classList.toggle('expanded');
  one('#showtopics').setAttribute('aria-expanded', show);
};
search.oninput = () => {
  group = '';
  if (location.hash !== '#help') history.replaceState(null, '', '#help');
  findHelp();
};
function route() {
  const key = location.hash.slice(1) || 'top';
  const help = /^help($|\/)/.test(key);
  deskEl.hidden = !help;
  one('#home').hidden = help;
  one('.skip').href = help ? '#search' : '#front';
  if (help) {
    group = '';
    search.value = '';
    findHelp(key.split('/')[1] || '');
    scrollTo(0, 0);
    return;
  }
  const section = key.split('-')[0];
  const blocks = all('[data-section]');
  const sub = blocks.some((d) => d.dataset.section === section);
  one('#front').hidden = sub;
  one('#sub').hidden = !sub;
  for (const block of blocks) block.hidden = block.dataset.section !== section;
  if (section === 'installera') {
    const picked = key.split('-')[1] || os;
    all('.platforms a').forEach((el) => {
      el.hidden = false;
      el.classList.toggle('current', el.dataset.platform === picked);
      el.style.order = el.dataset.platform === picked ? -1 : 0;
    });
  }
  one('.back a').href =
    section === 'installera' ? '#download' : section === 'apple' ? '#hemserver' : '#features';
  if (sub || key === 'top') scrollTo(0, 0);
  else document.getElementById(key === 'feedback' ? 'dricks' : key)?.scrollIntoView();
}
window.addEventListener('hashchange', route);
route();
