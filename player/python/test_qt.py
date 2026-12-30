"""Tests the binding with real Qt, without a screen. Run by tests/python.rs with two
films: a red one in 720p and a blue one in 576p. Both are 4 seconds and have audio.
The red one has a Swedish subtitle. The third film has only audio: a tone at 1000 Hz."""
import ctypes
import sys
import tempfile
import time

from PyQt6.QtGui import QImage, QSurfaceFormat
from PyQt6.QtWidgets import QApplication

import dopeplayer
import prov_qt


def main(red, blue, music):
    surface = QSurfaceFormat()
    surface.setVersion(3, 3)
    surface.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    QSurfaceFormat.setDefaultFormat(surface)
    app = QApplication(sys.argv[:1])
    video = prov_qt.Video("finnsinte")
    video.resize(640, 360)
    video.show()

    def play(seconds):
        """Runs the window. Returns how many pictures came while the drawing waited for the CPU.
        Mesa draws in threads of its own, and Qt merges what should be drawn meanwhile into one time."""
        end, missed = time.monotonic() + seconds, 0
        while time.monotonic() < end:
            wall, own = time.monotonic(), time.thread_time()
            app.processEvents()
            missed += round((time.monotonic() - wall - (time.thread_time() - own)) / 0.04)
            time.sleep(0.002)
        return missed

    def middle():
        color = video.grabFramebuffer().pixelColor(320, 180)
        return color.red(), color.green(), color.blue()

    def letters(top=False):
        image = video.grabFramebuffer()
        return sum(image.pixelColor(x, y).green() > 200 for y in (range(60) if top else range(300, 360)) for x in range(0, 640, 2))

    play(0.2)
    if not video.painter:
        print("ingen OpenGL i Qt här")
        return 77
    assert middle() == (0, 0, 0), middle()
    # Pictures of our own on top, also before anything plays: cyan, and a half-transparent red over it.
    video.player.overlay(1, 300, 160, 40, 40, 160, bytes((200, 100, 0, 255)) * 1600)
    red_half = ctypes.create_string_buffer(bytes((0, 0, 128, 128)) * 1600)
    assert middle() == (0, 100, 200), middle()
    video.player.overlay(2, 300, 160, 40, 40, 160, ctypes.addressof(red_half))
    assert all(abs(a - b) <= 1 for a, b in zip(middle(), (128, 50, 100))), middle()
    video.player.open(blue)
    play(0.5)
    assert abs(middle()[0] - 128) <= 1, middle()
    video.player.stop()
    assert abs(middle()[0] - 128) <= 1, middle()
    video.player.overlay(1)
    video.player.overlay(2)
    assert middle() == (0, 0, 0), middle()
    for wrong in [(3, 0, 0, 4, 4, 16, b"kort"), (3, 0, 0, 4, 4, 8, bytes(64))]:
        try:
            video.player.overlay(*wrong)
            raise SystemExit("bilden borde nekas")
        except ValueError:
            pass
    for path, wanted in [(red, (254, 0, 0)), (blue, (0, 0, 254))] * 3:
        video.player.open(path)
        busy = play(0.5)
        end = time.monotonic() + 5  # A loaded computer is slow to get going.
        while not (right := all(abs(a - b) < 6 for a, b in zip(middle(), wanted))) and time.monotonic() < end:
            busy += play(0.1)
        assert right, (path, middle())
    sounds = [t for t in video.player.tracks if t.kind == dopeplayer.AUDIO]
    assert len(sounds) == 1 and sounds[0].selected and sounds[0].codec == b"MPEG", list(sounds)
    assert video.player.choose(dopeplayer.AUDIO, sounds[0].id) and not video.player.choose(dopeplayer.TEXT, 77)
    before, drawn = video.player.state, video.drawn
    missed = play(2)
    after = video.player.state
    shown = after.shown - before.shown
    media = video.player.media
    assert (media.width, media.height, media.rate_num / media.rate_den) == (720, 576, 25), (media.width, media.height)
    assert media.has_video and media.has_audio and not media.waiting and not media.failed and media.buffered > 0.3
    info = video.player.info
    assert abs(info.av_sync) < 0.04 and 10_000 < info.video_bitrate < 4_000_000 and info.net_speed == 0, (info.av_sync, info.video_bitrate)
    assert info.container == b"MPEG-TS", info.container
    assert [getattr(info, n) for n in ("depth", "sampling", "transfer", "range")] == [8, 420, 1, 1], info.depth
    load, card = video.player.load, video.player.card_try
    assert (load.strain, load.on_card, load.skipped, card.state) == (0, 0, 0, dopeplayer.TRY_NONE)
    # The film is MPEG-2, which no GPU decodes with us. Then there is no test.
    assert not video.player.try_card() and video.player.card_try.state == dopeplayer.TRY_UNSUPPORTED
    assert video.player.card_try.why and dopeplayer.TRY_NO_ANSWER == 8
    print(f"{shown} bilder på 2 s, {video.drawn - drawn} ritade, {after.dropped} för sena, {missed} kom medan ritningen väntade")
    # The player should hand over all of them in time. If fewer are drawn, or any is dropped because it was
    # never drawn, it must be because the computer was busy.
    assert 46 <= shown <= 54 and after.dropped <= busy + missed and video.drawn - drawn + missed >= 44
    try:
        video.player.open("http://hemlis@/")
        raise SystemExit("adressen borde nekas")
    except OSError as error:
        assert "hemlis" not in str(error)
    video.player.open(red)
    play(0.5)
    assert letters() == 0
    video.player.set("text-language", "sv")
    play(0.2)
    assert letters() > 200, letters()
    video.player.set("text-delay", 60)
    play(0.2)
    assert letters() == 0
    video.player.set("text-delay", 0)
    play(0.2)
    assert letters() > 200
    player = video.player
    # A subtitle of our own at the top, at the same time as that of the film, and then in another style.
    with tempfile.NamedTemporaryFile("w", suffix=".srt") as file:
        file.write("1\n00:00:00,000 --> 00:00:09,000\nMMMMMMMMMM\n")
        file.flush()
        own = player.add_text(file.name, "swe", "Min")
        assert letters(top=True) == 0 and player.choose(dopeplayer.SECOND_TEXT, own)
        assert [t.name for t in player.tracks if t.second] == [b"Min"]
        play(0.3)
    assert letters(top=True) > 200 and letters() > 200
    assert player.choose(dopeplayer.SECOND_TEXT, dopeplayer.OFF)
    player.set("text-position", 0)
    play(0.2)
    assert letters(top=True) > 200 and letters() == 0
    player.set("text-position", "")
    play(0.2)
    usual = letters()
    player.set("text-size", 0.5)
    play(0.2)
    assert 0 < letters() < usual / 2, (usual, letters())
    player.set("text-size", "")
    assert player.seek(1)
    assert [(chapter.start, chapter.title.decode()) for chapter in player.chapters] == [(0, "Början"), (1.5, "Mitten å")]
    corner = lambda: video.grabFramebuffer().pixelColor(4, 180).red()
    for name, value, wanted in [("aspect", "1:1", 0), ("aspect", "stretch", 254), ("rotate", 90, 0), ("zoom", 0.5, 0), ("saturation", -100, 54)]:
        player.set(name, value)
        play(0.2)
        assert abs(corner() - wanted) < 6, (name, value, corner())
        player.set(name, "")
    play(0.2)
    assert corner() > 248
    image = QImage.fromData(player.still())
    assert (image.width(), image.height()) == (1280, 720) and image.pixelColor(640, 300).red() > 250
    assert player.still() != player.still(text=False)
    assert player.seek(1)  # The film is short, and on a loaded computer it has time to end.
    play(0.2)
    assert player.step() and player.state.paused
    play(0.2)
    at = player.state.position
    assert player.step(False)
    play(0.3)
    assert abs(at - player.state.position - 0.04) < 0.002, (at, player.state.position)
    assert player.repeat(1, 2) and player.repeat() and not player.repeat(2, 1)
    player.set("speed", 2)
    player.pause(False)
    play(0.3)
    at, begun = player.state.position, time.monotonic()
    play(1)
    speed = (player.state.position - at) / (time.monotonic() - begun)
    assert 1.7 < speed < 2.3, speed
    player.set("speed", 1)
    assert player.choose(dopeplayer.TEXT, dopeplayer.OFF)
    play(0.2)
    assert letters() == 0
    # Red at 203 cd/m² as PQ in BT.2020, computed from BT.2087 and BT.2100.
    assert video.player.media.hdr == 0 and abs(middle()[0] - 254) < 6, middle()
    video.painter.hdr(True)
    assert all(abs(a - b) < 6 for a, b in zip(middle(), (136, 83, 56))), middle()
    video.painter.hdr(False)
    assert abs(middle()[0] - 254) < 6, middle()
    # Only audio: black until someone wants a figure of the music, and still when paused.
    def lit():
        image = video.grabFramebuffer()
        return [(x, y) for y in range(0, 360, 4) for x in range(640) if max(image.pixelColor(x, y).getRgb()[:3]) > 60]

    player.open(music)
    play(1)
    assert lit() == [], len(lit())
    player.set("visualizer-color", "#00ff00")
    for name in ("bars", "freqs", "wave", "spectrum", "scope"):
        player.set("visualizer", name)
        before = video.drawn
        missed = play(0.8)
        end = time.monotonic() + 5  # Here too the drawing may have to wait for the CPU.
        while len(shown := lit()) <= 20 and missed and time.monotonic() < end:
            missed += play(0.1)
        print(f"{name}: {(video.drawn - before) / 0.8:.0f} ritningar i sekunden, {len(shown)} av 57600 punkter lyser")
        assert len(shown) > 20 and 10 - missed <= video.drawn - before and (missed or video.drawn - before <= 32), (name, len(shown), video.drawn - before)
        color = video.grabFramebuffer().pixelColor(*shown[len(shown) // 2])
        assert color.green() >= max(color.red(), color.blue()), (name, color.getRgb())
    player.pause()
    play(0.2)
    before = video.drawn
    play(0.5)
    assert video.drawn == before, "inget rör sig i paus"
    player.pause(False)
    player.set("visualizer", "no")
    play(0.3)
    assert lit() == []
    video.shut()
    print("klart")
    return 0


sys.exit(main(*sys.argv[1:]))
