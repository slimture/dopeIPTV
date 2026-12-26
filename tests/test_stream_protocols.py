"""What a copy of an HLS channel is handed (core/restream.own_opener): an
alias through the app's bridge, and nothing of the address."""

from __future__ import annotations

from dopeiptv.core import own_convert


def test_server_modes_hls_copy_is_handed_an_alias(monkeypatch):
    from dopeiptv.core import restream

    seen = {}

    class Fake:
        reconnects, error = 0, ""

        def __init__(self, source, to, form, options=None, **_kw):
            seen.update(source=source, form=form, options=dict(options or {}))

        def poll(self):
            return 0

        def close(self):
            pass

    monkeypatch.setattr(own_convert, "Conversion", Fake)
    restream.own_opener(None)("https://h.invalid/x/index.m3u8").close()
    said = " ".join([seen["source"], *map(str, seen["options"].values())])
    assert seen["form"] == "ts" and ".stream.invalid/" in seen["source"]
    assert "h.invalid" not in said and seen["options"]["proxy"].startswith("http://")
