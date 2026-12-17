// Dev-only Chromium smoke test. No network requests or real downloads.
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { chromium } = require('playwright');
require('./build.cjs');
const html = readFileSync(__dirname + '/index.html', 'utf8');

async function check(browser, width) {
  const mobile = width < 500;
  const page = await browser.newPage({
    viewport: { width, height: mobile ? 844 : 920 },
    userAgent: mobile ? 'iPhone' : 'Macintosh',
  });
  page.setDefaultTimeout(4000);
  const errors = [];
  page.on('pageerror', (err) => errors.push(err.message));
  const url = 'https://preview.invalid/';
  await page.route('**/*', (route) =>
    route.request().url() === url ? route.fulfill({ contentType: 'text/html', body: html }) : route.abort(),
  );
  await page.goto(url);
  await page.evaluate(() => document.fonts.ready);
  assert.deepEqual(errors, []);
  const click = (s) => page.locator(s).click();
  const visible = (s) => page.locator(s).first().waitFor({ state: 'visible' });
  const fits = async () =>
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
  await fits();
  assert.equal(await page.locator('#front:visible').count(), 1);
  assert.equal(await page.locator('header .tip:visible').count(), 1);
  assert.equal(await page.locator('.entry').count(), 86);
  assert.equal(await page.evaluate(() => helpdata.flatMap((g) => g.items).length), 151);
  assert.equal(
    await page.evaluate(
      () =>
        document.querySelectorAll('[id]').length -
        new Set([...document.querySelectorAll('[id]')].map((e) => e.id)).size,
    ),
    0,
  );
  assert.equal(
    await page.evaluate(() =>
      Array.from(document.querySelectorAll('img[data-photo]')).every((im) => im.naturalWidth > 0),
    ),
    true,
  );
  await click('.hero [data-view="guide"]');
  await click('.mainshot');
  await visible('dialog[open]');
  await page.keyboard.press('Escape');
  for (const [a, view] of [
    ['tv', 'multi'],
    ['film', 'library'],
    ['soffan', null],
    ['apple', 'phone'],
  ]) {
    await click('#front a:not(#primary)[href="#' + a + '"]');
    const s = '[data-section="' + a + '"]';
    await visible(s);
    await fits();
    if (view) await click(s + ' button[data-view="' + view + '"]');
    await click('.back a');
    await visible('#front');
  }
  await click('#musik a');
  await visible('#q-local-music[open]');
  await page.fill('#search', 'server');
  assert.equal(await page.locator('#answers details').count(), 6);
  assert.equal(await page.locator('#answers details[open]').count(), 0);
  await page.locator('#answers summary').first().click();
  await page.locator('#answers summary').nth(1).click();
  assert.equal(await page.locator('#answers details[open]').count(), 1);
  await click('#next');
  assert.equal(await page.locator('#answers details').count(), 12);
  await fits();
  await click('header .logo');
  await visible('#front');
  await click('.allbtn');
  await page.fill('#query', 'musik');
  await visible('#matches .entry a');
  await page.locator('#matches .entry a').first().click();
  await visible('#answers details[open]');
  await click('header .logo');
  await visible('#front');
  await click('.oslinks a[href="#installera-Linux"]');
  await visible('a[data-platform="Linux"].current');
  await fits();
  assert.deepEqual(errors, []);
  console.log('OK', width);
  await page.close();
}
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM || undefined });
  try {
    for (const width of [1440, 390, 320, 768, 1024, 1260]) await check(browser, width);
  } finally {
    await browser.close();
  }
})().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
