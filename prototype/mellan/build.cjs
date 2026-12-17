// Standalone Swedish design preview. No change to the website's release renderer.
const { readFileSync, writeFileSync } = require('node:fs');
const { resolve, extname } = require('node:path');
const read = (path, encoding = 'utf8') => readFileSync(resolve(__dirname, path), encoding);
const json = (path) => JSON.parse(read(path));
const asScript = (value) => JSON.stringify(value).replaceAll('<', '\\u003c');
const asText = (value) => value.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
const mime = { '.png': 'image/png', '.webp': 'image/webp', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };
function dataURL(path) {
  const type = mime[extname(path)];
  if (!type) throw Error('Unknown asset type ' + path);
  return 'data:' + type + ';base64,' + read(path, 'base64');
}
const icons = json('icons.json');
function icon(key, size) {
  if (!Object.hasOwn(icons, key)) throw Error('Unknown icon ' + key);
  return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[key]}</svg>`;
}
const languages = json('../../site/i18n.json').names;
const words = json('../../site/lang/sv.json');
const topics = json('../../site/help.json').groups;
const features = json('../../site/features.json').groups;
const featureIcons = {
  watch: 'tv',
  places: 'search',
  guide: 'grid',
  sources: 'box',
  cast: 'cast',
  library: 'disc',
  personal: 'star',
  privacy: 'shield',
  nerd: 'code',
};
const titles = { nerd: 'Avancerat', personal: 'Profiler och synk', library: 'Egna filer, musik och radio' };
const url = 'https://dopeiptv.org';

// Use the same reviewed HTML answers and placeholders as the website.
function question(id) {
  const base = 'help_' + id.replaceAll('-', '_');
  const q = words[base + '_q'];
  const a = words[base + '_a']
    .replaceAll('%LANGS%', '<p>' + Object.values(languages).map(asText).join(' · ') + '</p>')
    .replaceAll('%SUPPORT%', url + '/support/')
    .replaceAll('href="/', 'href="' + url + '/')
    .replaceAll('href="#', 'href="#help/');
  if (!q || /<(?!\/?(?:p|b|pre|code|a|ul|li|span|ol|em)\b)[a-z]/i.test(a) || /on\w+\s*=|javascript:/i.test(a))
    throw Error('Check help article ' + id);
  return { id, q: asText(q), a };
}
const helpdata = topics.map((g) => ({
  id: g.k,
  name: asText(titles[g.k] || words[g.title]),
  items: g.items.map(question),
}));
const ids = new Set(helpdata.flatMap((g) => g.items.map((item) => item.id)));
function category({ k, items }) {
  const title = asText(titles[k] || words['fl_g_' + k]);
  const entries = items.map(([key, id]) => {
    if (!ids.has(id)) throw Error('Missing help for feature ' + key);
    const name = asText(words['fl_' + key + '_h']);
    const description = asText(words['fl_' + key + '_p']);
    return `<div class="entry"><h4>${name}</h4><p>${description}</p><a class="text" href="#help/${id}">Hjälp${icon('arr', 17)}</a></div>`;
  });
  return `<details name="cats"><summary>${icon(featureIcons[k], 21)}<b>${title}</b><span>${items.length}</span>${icon('chev', 16)}</summary>${entries.join('')}</details>`;
}

const photos = Object.fromEntries(
  Object.entries(json('pictures.json')).map(([key, path]) => [key, dataURL(path)]),
);
const fields = {
  count: features.reduce((n, g) => n + g.items.length, 0),
  catalog: features.map(category).join(''),
  languages: Object.entries(languages)
    .map(([id, t]) => `<a href="${url}/?lang=${id}" lang="${id}">${asText(t)}</a>`)
    .join(''),
  styles: read('styles.css').replace('__FONT__', dataURL('../../public/fonts/inter-latin-wght-normal.woff2')),
  logo: dataURL('../../public/favicon.svg'),
  script: `const helpdata=${asScript(helpdata)};\nconst photos=${asScript(photos)};\n${read('app.js')}`,
};
const html = read('template.html').replace(/\{\{([\w:]+)\}\}/g, (_, name) => {
  if (name.startsWith('icon:')) {
    const [, key, size] = name.split(':');
    return icon(key, size);
  }
  if (!Object.hasOwn(fields, name)) throw Error('Unknown template field ' + name);
  return fields[name];
});
const markup = html.split('<script>', 1)[0];
for (const [, key] of markup.matchAll(/data-(?:photo|view)="([^"]+)"/g)) {
  if (!Object.hasOwn(photos, key)) throw Error('Unknown picture ' + key);
}
for (const [, id] of markup.matchAll(/href="#help\/([^"]+)"/g)) {
  if (!ids.has(id)) throw Error('Invalid help link ' + id);
}
writeFileSync(resolve(__dirname, 'index.html'), html);
console.log(
  'Built prototype/mellan/index.html with ' + fields.count + ' features and ' + ids.size + ' help articles.',
);
