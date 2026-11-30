"""Where the app's memory goes (core/mem_report.py): /proc read as from
outside, mappings named by their file's own name - never a path - and
what malloc_trim handed back."""
from __future__ import annotations

from dopeiptv.core import mem_report

STATUS = """Name:\tdopeiptv
VmPeak:\t 3000000 kB
VmRSS:\t 1740800 kB
RssAnon:\t 1433600 kB
RssFile:\t  296960 kB
RssShmem:\t   10240 kB
VmSwap:\t       0 kB
Threads:\t61
Bogus:\tnot a number
"""

SMAPS = """5600-5700 r-xp 00000000 08:01 1234 /home/someone/.local/apps/dopeIPTV.AppImage
Size:               1024 kB
Rss:                 512 kB
7f00-7f10 rw-p 00000000 00:00 0
Rss:              900000 kB
7f10-7f20 r-xp 00000000 08:01 99 /usr/lib/libnvidia-glcore.so.580.95.05
Rss:              150000 kB
7f20-7f30 r--p 00100000 08:01 99 /usr/lib/libnvidia-glcore.so.580.95.05
Rss:               20000 kB
7f30-7f40 rw-p 00000000 00:00 0                          [heap]
Rss:              300000 kB
7f40-7f50 rw-s 00000000 00:05 7 /memfd:mpv (deleted)
Rss:                 100 kB
7f50-7f60 rw-p 00000000 00:00 0
Rss:                 x kB
"""


def test_status_reads_the_fields_and_passes_over_anything_else():
    st = mem_report.status(STATUS)
    assert st == {"VmRSS": 1740800, "RssAnon": 1433600, "RssFile": 296960,
                  "RssShmem": 10240, "VmSwap": 0, "Threads": 61}
    assert mem_report.status("") == {}
    assert mem_report.status("VmRSS:\t" + "9" * 40 + " kB") == {}


def test_mappings_are_grouped_by_their_files_own_name_never_a_path():
    top = mem_report.mappings(SMAPS)
    assert top[0] == ("anonymous", 900000)
    assert ("[heap]", 300000) in top
    assert ("libnvidia-glcore.so.580.95.05", 170000) in top
    assert ("dopeIPTV.AppImage", 512) in top
    assert ("memfd:mpv (deleted)", 100) in top
    assert not any("/" in name for name, _kb in top)
    assert "someone" not in repr(top)
    assert len(mem_report.mappings(SMAPS, top=2)) == 2
    assert mem_report.mappings("garbage\nRss: 5 kB\n") == []


def test_the_section_says_the_process_the_parts_the_largest_and_the_trim():
    reads = iter([STATUS, SMAPS, STATUS.replace("1740800", "1536000")])
    out = mem_report.lines([("mpv's cache", "120 MB held")], read=lambda p: next(reads),
                           trimmer=lambda: True)
    text = "\n".join(out)
    assert out[0] == "Memory:"
    assert "resident: 1700 MB, own 1400 MB, files 290 MB, shared 10 MB" in text
    assert "threads: 61" in text and "mpv's cache: 120 MB held" in text
    assert "largest: anonymous 879 MB" in text
    assert "handed back by malloc_trim: 200 MB (resident now 1500 MB)" in text
    assert "swapped out" not in text                       # none: not said


def test_without_proc_only_what_is_known_is_said():
    out = mem_report.lines([("pictures held", "3 MB")], read=lambda p: "", trimmer=lambda: False)
    assert out[0] == "Memory:" and out[-1] == "  pictures held: 3 MB"
    assert len(out) == 3


def test_trim_is_nothing_where_there_is_no_glibc(monkeypatch):
    def missing(name):
        raise OSError(name)
    assert mem_report.trim(missing) is False

    class _Libc:
        def malloc_trim(self, pad):
            return 1
    monkeypatch.setattr(mem_report.sys, "platform", "linux")
    assert mem_report.trim(lambda name: _Libc()) is True
    monkeypatch.setattr(mem_report.sys, "platform", "darwin")
    assert mem_report.trim(lambda name: _Libc()) is False
