"""packaging/build-inputs.json: every pinned download can still be fetched later."""
from __future__ import annotations

import datetime
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_a_file_upstream_keeps_for_thirty_days_has_a_source_that_stays():
    """zhongfly/mpv-winbuild removes a build after 30 days, and every Windows
    build of ours stops that day unless a release of ours is listed too
    (docs/MAINTAINING.md, "To take a newer libmpv"). Told five days ahead."""
    pins = json.loads((ROOT / "packaging" / "build-inputs.json").read_text(encoding="utf-8"))["inputs"]
    seen = 0
    for name, entry in pins.items():
        urls = [s.get("url", "") for s in entry.get("sources") or []]
        for url in urls:
            m = re.search(r"/mpv-winbuild/releases/download/(\d{4})-(\d\d)-(\d\d)-", url)
            if not m:
                continue
            seen += 1
            age = (datetime.date.today() - datetime.date(*map(int, m.groups()))).days
            assert age < 25 or any("/slimture/dopeIPTV/releases/download/v" in u for u in urls), (
                f"{name}: upstream removes this build about now - add the Windows zip of a release "
                "of ours that shipped it as the second source")
    assert seen == 2
