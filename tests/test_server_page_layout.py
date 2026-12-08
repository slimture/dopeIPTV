"""The server's page in a real browser: a setting whose control stands under
its words ("What it serves" over its sources) keeps its words as tall as
they are - a flex basis meant for a width once made them 220 px tall in a
column, a wide gap above the sources."""
from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

from dopeiptv import i18n
from dopeiptv.core import server_page
from dopeiptv.ui import theme

_LOOK = r"""
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 900, height: 900 } });
  await p.goto('file://' + process.argv[2]);
  const got = await p.evaluate(() => {
    const box = document.getElementById('sources');
    for (const n of ['Pirat', 'Pappa', 'Jellyfin test']) {
      const d = document.createElement('div'); d.className = 'src';
      const l = document.createElement('label'); l.className = 'check';
      const i = document.createElement('input'); i.type = 'checkbox';
      const w = document.createElement('b'); w.textContent = n;
      l.append(i, w); d.append(l); box.append(d);
    }
    for (let e = box; e; e = e.parentElement) e.hidden = false;
    document.getElementById('lSources').textContent = 'What it serves';
    document.getElementById('lSourcesHint').textContent = 'None chosen: the active source.';
    const what = box.parentElement.querySelector('.what');
    const w = what.getBoundingClientRect(), s = box.getBoundingClientRect();
    return {height: w.height, gap: s.top - w.bottom};
  });
  process.stdout.write(JSON.stringify(got));
  await b.close();
})();
"""


def _node():
    node = shutil.which("node")
    if not node:
        return None
    env = dict(os.environ)
    try:
        root = subprocess.run([node, "-p", "require('path').resolve(process.execPath, '../../lib/node_modules')"],
                              capture_output=True, text=True, timeout=20).stdout.strip()
        env["NODE_PATH"] = os.pathsep.join(p for p in (env.get("NODE_PATH", ""), root) if p)
        exe = subprocess.run([node, "-e", "process.stdout.write(require('playwright').chromium.executablePath())"],
                             capture_output=True, text=True, timeout=20, env=env).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return (node, env) if exe and os.path.exists(exe) else None


def test_a_stacked_setting_keeps_its_words_as_tall_as_they_are(tmp_path):
    found = _node()
    if found is None:
        pytest.skip("no Playwright with its Chromium here")
    node, env = found
    palette = theme.THEMES[next(iter(theme.THEMES))]
    html, _csp = server_page.render(palette, palette, {k: i18n.tr(k) for k in server_page.WORDS})
    page = tmp_path / "page.html"
    page.write_bytes(html)
    script = tmp_path / "look.js"
    script.write_text(_LOOK)
    r = subprocess.run([node, str(script), str(page)], capture_output=True, text=True,
                       timeout=90, env=env)
    assert r.returncode == 0, r.stderr[-2000:]
    got = json.loads(r.stdout)
    assert got["height"] < 80, got
    assert 0 <= got["gap"] < 30, got
