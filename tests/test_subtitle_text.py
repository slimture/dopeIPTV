"""A subtitle translated from Arabic or Hebrew can keep right-to-left marks
around every line, which put a Swedish line's full stop in front (".Hej
då"). They are taken out of lines with no right-to-left letter, and kept
where there is one."""
import os

import pytest

from dopeiptv.media.subtitle_text import fixed_bytes, strip_stray_marks

RLE, PDF, RLI, PDI, RLM = "‫", "‬", "⁧", "⁩", "‏"
CUE = "1\n00:00:01,000 --> 00:00:02,000\n"


def test_marks_leave_lines_without_rtl_letters():
    text = f"{CUE}{RLE}Hej då.{PDF}\n{RLI}Är du klar?{PDI}\n"
    assert strip_stray_marks(text) == f"{CUE}Hej då.\nÄr du klar?\n"


def test_arabic_and_hebrew_lines_keep_theirs():
    arabic = f"{RLE}مرحبا.{PDF}\n"
    hebrew = f"{RLM}שלום.\n"
    text = arabic + f"{RLE}Hello.{PDF}\n" + hebrew
    assert strip_stray_marks(text) == arabic + "Hello.\n" + hebrew


@pytest.mark.parametrize("mark", [RLM, "\u061c"])
def test_a_direction_mark_alone_is_not_a_letter(mark):
    line = f"{mark}Hej då.{mark}\r\n{mark}Är du klar?\r\n"
    assert strip_stray_marks(line) == "Hej då.\r\nÄr du klar?\r\n"
    assert strip_stray_marks(mark + "مرحبا؟") == mark + "مرحبا؟"


def test_text_without_marks_is_untouched():
    text = "Hej då.\r\nÄr du klar?\r\n"
    assert strip_stray_marks(text) is text


def test_fixed_bytes_keeps_the_files_encoding():
    srt = f"{CUE}{RLE}Hej då.{PDF}\n"
    clean = f"{CUE}Hej då.\n"
    assert fixed_bytes(srt.encode("utf-8")) == clean.encode("utf-8")
    bom = fixed_bytes(srt.encode("utf-8-sig"))
    assert bom.startswith(b"\xef\xbb\xbf") and bom.decode("utf-8-sig") == clean
    assert fixed_bytes(srt.encode("utf-16")).decode("utf-16") == clean
    # Nothing to take out, or not a Unicode file: left alone.
    assert fixed_bytes(clean.encode("utf-8")) is None
    assert fixed_bytes("Hej då.\n".encode("cp1252")) is None


def test_the_player_loads_a_fixed_copy_under_the_same_name(
        tmp_path, monkeypatch):
    pytest.importorskip("PyQt6")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    from dopeiptv.media.embedded import _subtitle_to_load
    src = tmp_path / "Show.S01E01.sv.srt"
    src.write_text(f"{CUE}{RLE}Hej då.{PDF}\n", encoding="utf-8")
    loaded = _subtitle_to_load(str(src))
    assert loaded != str(src)
    # The same name, so mpv still reads the language from it.
    assert os.path.basename(loaded) == "Show.S01E01.sv.srt"
    with open(loaded, encoding="utf-8") as fh:
        assert fh.read() == f"{CUE}Hej då.\n"
    assert RLE in src.read_text(encoding="utf-8")       # the original stays
    plain = tmp_path / "plain.srt"
    plain.write_text(f"{CUE}Hej.\n", encoding="utf-8")
    assert _subtitle_to_load(str(plain)) == str(plain)
    missing = str(tmp_path / "missing.srt")
    assert _subtitle_to_load(missing) == missing


def test_old_copies_go_and_nothing_else_does(tmp_path, monkeypatch):
    """The copies name what was watched, and were kept for ever."""
    pytest.importorskip("PyQt6")
    from dopeiptv.core import app_folders
    from dopeiptv.media import tracks
    monkeypatch.setattr(app_folders, "cache", lambda: str(tmp_path))
    now = 1_800_000_000
    base = tmp_path / "subtitles"

    def copy(folder, name, days):
        path = base / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
        os.utime(path, (now - days * 86400,) * 2)
        return path
    old, new = copy("a" * 12, "Old.sv.srt", 31), copy("b" * 12, "New.sv.srt", 29)
    other = copy("kept by something else", "Old.srt", 400)
    assert tracks.sweep_subtitle_copies(now) == 1
    assert not old.parent.exists() and new.exists() and other.exists()
    monkeypatch.setattr(app_folders, "cache", lambda: str(tmp_path / "none"))
    assert tracks.sweep_subtitle_copies(now) == 0


def test_the_copies_are_swept_once_long_after_the_start_and_never_while_a_film_plays(monkeypatch):
    pytest.importorskip("PyQt6")
    from dopeiptv.core import workers
    from dopeiptv.media import tracks
    from dopeiptv.ui.mw_privacy import _PrivacyMixin
    ran = []
    monkeypatch.setattr(workers, "run_async", lambda _pool, fn, *_a: ran.append(fn))

    class Window(_PrivacyMixin):
        pool = None
        _playing_key = "a film"
    w = Window()
    for _minute in range(30):
        w._sweep_subtitle_copies()
    assert not ran
    w._playing_key = None
    for _minute in range(30):
        w._sweep_subtitle_copies()
    assert ran == [tracks.sweep_subtitle_copies]
    w = Window()
    w._playing_key = None
    for _minute in range(w.SUBS_SWEEP_MIN - 1):
        w._sweep_subtitle_copies()
    assert len(ran) == 1
