"""The player's own settings: the text, the table against what the player
takes, and that they reach it."""
import os
import random
import re
import time
from pathlib import Path

import pytest

from dopeiptv import i18n
from dopeiptv.core import own_settings as own

HERE = Path(__file__).resolve()


def _player_root():
    """The player's own folder: named, or the one this tree lies inside."""
    for each in (os.environ.get("DOPEPLAYER_ROOT", ""), HERE.parents[1] / "player"):
        if each and (Path(each) / "src" / "c.rs").is_file():
            return Path(each)
    return None


ROOT = _player_root()


@pytest.fixture(autouse=True)
def _language():
    was = i18n.current_language()
    i18n.set_language("sv")
    yield
    i18n.set_language(was)


@pytest.fixture
def dopeplayer(monkeypatch):
    lib = ROOT and ROOT / "target" / "release" / "libdopeplayer.so"
    if not lib or not lib.is_file():
        pytest.skip("the player is not built here")
    monkeypatch.setenv("DOPEPLAYER_LIB", str(lib))
    monkeypatch.syspath_prepend(str(ROOT / "python"))
    try:
        return pytest.importorskip("dopeplayer")
    except AttributeError as e:
        pytest.skip(f"NOT TRIED - the player's library is older than its Python: {e}")


# -- the table against the player ------------------------------------------------

@pytest.mark.skipif(ROOT is None, reason="the player's source is not here")
def test_the_table_has_every_setting_the_player_has():
    """A name new in the player fails here until it is described in CHOICES,
    or kept from the person in NOT_HERE."""
    source = (ROOT / "src" / "c.rs").read_text(encoding="utf-8")
    # The names are in choose; before the player had it, in set itself.
    body = source[source.index("fn choose(&mut self" if "fn choose(&mut self" in source else "fn set(&mut self"):]
    body = body[:re.search(r"\n    }\n", body).end()]
    # The arms of the outermost match alone.
    arms = re.findall(r"^            ((?:\"[a-z-]+\"(?: \| )?)+)(?: if .*?)? =>", body, re.M)
    theirs = {name for arm in arms for name in re.findall(r'"([a-z-]+)"', arm)}
    assert len(theirs) > 20
    ours = own.CHOICES.keys() | (own.NOT_HERE.keys() - {"header:"})
    assert theirs <= ours, f"new in the player: describe in CHOICES, or keep away in NOT_HERE: {sorted(theirs - ours)}"
    gone = ours - theirs
    assert gone <= own.NEWER, f"the player has none of: {sorted(gone - own.NEWER)}"
    if gone:
        pytest.skip(f"ALL BUT THESE MATCH - the player's source at {ROOT} is older and lacks: {', '.join(sorted(gone))}")


def test_the_player_takes_what_the_table_takes(dopeplayer):
    player = dopeplayer.Player()
    lacks = []
    try:
        for name, choice in own.CHOICES.items():
            for value in (choice.example, "", *own_ends(choice)):
                good = own.checked(name, value)[1]
                try:
                    player.set(name, good)
                except ValueError:
                    assert {name, f"{name} {good}"} & own.NEWER, f"the player refuses {name} = {good}"
                    lacks.append(name if name in own.NEWER else f"{name} {good}")
            if name not in ("audio-output", "audio-language", "text-language"):
                for bad in ("bogus!", "1e99"):
                    with pytest.raises(ValueError):
                        own.checked(name, bad)
                    with pytest.raises(ValueError):
                        player.set(name, bad)
        with pytest.raises(ValueError):
            player.set("no-such-setting", "1")
    finally:
        player.close()
    if lacks:
        pytest.skip(f"ALL BUT THESE WORK - this player is older than the app and lacks: {', '.join(dict.fromkeys(lacks))}")


def own_ends(choice):
    """The ends of its range, or each of its words, from the words shown."""
    values = own.said(choice.values) if choice.name != "crop" else ""
    if m := re.match(r"(-?[\d.]+)(?: \(\w+\))? till (-?[\d.]+)", values):
        return m.groups()
    return [v.strip() for v in values.split(",") if re.fullmatch(r"[a-z]+|\d+|\d+:\d+", v.strip())]


# -- the text --------------------------------------------------------------------------

TEXT = """
text-size = 1.2          # for everything
text-color = #FFCC00
[film]
text-size = 1,5
speed = 1.25
[källa: Min  Tjänst]
text-size = 2
[kanal: SVT1 HD]
text-size = 3
deinterlace = nej
"""


def test_the_most_exact_wins():
    s = own.parse(TEXT)
    assert s.problems == []
    size = lambda *of: s.of(own.playing(*of)).get("text-size")
    assert size("live") == "1.2" and s.of(None)["text-color"] == "#FFCC00"
    assert size("vod") == size("movie") == "1.5"
    assert size("movie", "min tjänst") == "2"
    assert size("live", "Min Tjänst", "svt1 hd") == "3"
    assert size("live", "", "Mitt namn", "SVT1 HD") == "3"
    assert s.of(own.playing("live", "", "SVT1 HD"))["deinterlace"] == "no"
    assert "speed" not in s.of(own.playing("live"))


@pytest.mark.parametrize("line, words", [
    ("txt-size = 1", 'Menade du "text-size"?'),
    ("text-size = 9", "0.25 till 4"),
    ("text-size", "="),
    ("sub-scale = 1", 'Här heter det "text-size"'),
    ("proxy = x", "går inte att sätta här"),
    ("header:Cookie = x", "går inte att sätta här"),
    ("clearkey = x", "går inte att sätta här"),
    ("user-agent = x", "Nerd › Nätverk"),
    ("[flim]", "film"),
    ("[kanal:]", ""),
])
def test_nothing_wrong_is_left_unsaid(line, words):
    s = own.parse(f"# first\n\n{line}\nspeed = 1.5")
    # A wrong heading: what is under it counts for nothing, and that is said.
    assert [p.line for p in s.problems] == ([3, 4] if line.startswith("[") else [3]), s.problems
    assert words in str(s.problems[0]), s.problems[0]


def test_what_was_wrong_is_not_repeated_where_it_may_be_a_secret():
    s = own.parse("proxy = http://user:hunter2@example.org\nheader:Authorization = hunter2")
    assert len(s.problems) == 2 and "hunter2" not in " ".join(map(str, s.problems))
    t = own.translate("http-proxy=http://user:hunter2@example.org\nhttp-header-fields=Cookie: hunter2\nuser-agent=hunter2")
    assert "hunter2" not in t.text and len(t.left) == 3


def test_rubbish_is_said_and_never_more():
    rnd = random.Random(2)
    parts = [*own.CHOICES, "=", "=", "\n", "\n", "[", "]", ":", "#", "kanal", "nan", "inf", "-1", "1e400", "💥", "\0", "٣", "1/0", "16:0", "0:0"]
    for _ in range(2000):
        text = " ".join(rnd.choices(parts, k=rnd.randint(0, 30)))
        for name, value in own.parse(text).of(own.playing("live", "a", "b")).items():
            if name in ("audio-language", "text-language"):
                continue                # nan is a language there
            assert "nan" not in value.lower() or not re.fullmatch(r"[-+]?(nan|inf)", value.lower())
        own.translate(text)
    begun = time.perf_counter()
    own.parse("txt-size = 1\n" * 100_000)
    own.translate("sub-scael=1\n" * 100_000)
    assert time.perf_counter() - begun < 5


def test_mpv_options_become_ours():
    t = own.translate("""
# my own
sub-scale=1.3
--sub-color='#FFFFCC00'
alang=swe,eng
no-deinterlace
glsl-shaders=~/x.glsl
script-opts=osc-x=1
volume=80
frobnicate=1
[my-profile]
sub-scale=9
""")
    assert "text-size = 1.3" in t.lines and "deinterlace = no" in t.lines and "audio-language = swe, eng" in t.lines
    assert [left.name for left in t.left] == ["glsl-shaders", "script-opts", "volume", "frobnicate", "[my-profile]"]
    assert all(left.why for left in t.left)
    assert own.parse(t.text).problems == []


# -- onto the player ----------------------------------------------------------------------

@pytest.fixture
def ours(dopeplayer, monkeypatch):
    """An OwnPlayer whose given settings are written down."""
    from dopeiptv.media import own_player
    given = []
    real = dopeplayer.Player.set
    monkeypatch.setattr(dopeplayer.Player, "set", lambda self, name, value: (given.append((name, value)), real(self, name, value))[1])
    monkeypatch.setattr(dopeplayer.Player, "open", lambda self, address: given.append(("open", "")))

    class Core:
        _closed = False
        def __init__(self):
            self._todo = self
            self._player = None
        def put(self, job):
            job()
    core = Core()
    core._player = player = own_player.OwnPlayer(None, core)
    own_player.main_core(lambda: core)
    given.clear()
    yield own_player, player, given
    own_player.install("")
    own_player.main_core(lambda: None)
    own_player.now_plays(own.playing(""))
    player.close()
    core._player = None


def test_they_are_laid_as_a_stream_opens_and_taken_back(ours):
    own_player, player, given = ours
    player.set("text-size", "1.1")
    own_player.install("[film]\ntext-size = 2")
    own_player.now_plays(own.playing("movie"))
    player.open("")
    assert given == [("text-size", "1.1"), ("text-size", "2"), ("open", "")]
    given.clear()
    player.set("text-size", "1.1")                  # the app says the same again
    assert given == []
    player.set("text-size", "1.4")                  # the person's hand on a control
    assert given == [("text-size", "1.4")]
    player.open("")
    assert given[-2:] == [("text-size", "2"), ("open", "")]
    own_player.now_plays(own.playing("live"))
    player.open("")
    assert given[-2:] == [("text-size", "1.4"), ("open", "")]


def test_a_change_counts_while_it_plays_and_a_scripts_until_the_next(ours):
    own_player, player, given = ours
    own_player.install("speed = 1.5")
    assert given == [("speed", "1.5")]
    own_player.script("speed", "2")
    own_player.script("zoom", "fill")
    assert given[-2:] == [("speed", "2"), ("zoom", "fill")]
    own_player.script("speed", None)
    assert given[-1] == ("speed", "1.5")
    player.open("")
    assert given[-2:] == [("zoom", ""), ("open", "")]
    own_player.install("")
    assert given[-1] == ("speed", "")


def test_a_hand_on_the_control_wins_where_it_is_put_to_the_apps_own_value(ours):
    own_player, player, given = ours
    player.set("sharpen", "0")
    own_player.install("sharpen = 1")
    player.open("")
    given.clear()
    player.let_go("sharpen")                        # Off, which the app had anyway
    player.set("sharpen", "0")
    assert given[-1] == ("sharpen", "0") and player.value("sharpen") == "0"
    player.let_go("speed")                          # nothing of theirs there
    player.open("")
    assert given[-2:] == [("sharpen", "1"), ("open", "")]


@pytest.mark.parametrize("name", [
    "file:'|touch /tmp/x',raw", "alsa/file:'|touch /tmp/x',raw", "file:out.raw,raw", "FILE:out.raw", "tee:default,out.raw,raw",
    "plug:'file:out.raw'", "plug:file:out.raw", "pcm.file:x,raw", "pcm.tee:null,x,raw",
    "file :x,raw", "default:SERVER=192.0.2.1", "plug:SLAVE=tee", 'plug:"tee:default,x"', "hw:0|x", "{type file}", "/tmp/x", "oss:/dev/dsp",
    "pulse:x',SERVER='tcp:example.org", "pulse:x\\",
])
def test_a_sound_output_is_a_name_and_starts_nothing(monkeypatch, name):
    """ALSA's own way to say that the sound goes to a program or a file: a
    script from somebody else could start any program with it."""
    monkeypatch.setattr(own.sys, "platform", "linux")
    with pytest.raises(ValueError):
        own.checked("audio-output", name)
    assert own.parse(f"audio-output = {name}").of(None) == {}


@pytest.mark.parametrize("platform, name", [
    *(("linux", n) for n in ("default", "pulse", "pipewire", "hw:0,3", "plughw:CARD=PCH,DEV=0", "hdmi:CARD=NVidia,DEV=1",
                             "sysdefault:CARD=Generic_1", "surround51:CARD=PCH,DEV=0", "plug:dmix", "my equalizer",
                             "iec958:CARD=PCH,DEV=0,AES0=6", "pulse:alsa_output.pci-0000_00_1f.3.analog-stereo",
                             "pulse:bluez_output.AA:BB:CC:DD:EE:FF.1")),
    ("win32", "{0.0.0.00000000}.{b3f8fa53-0004-438e-9003-51a46e139bfc}"),
    ("darwin", "AppleUSBAudioEngine:Maker:A/B Thing:1120000:1"),
])
def test_every_real_sound_output_is_still_taken(monkeypatch, platform, name):
    monkeypatch.setattr(own.sys, "platform", platform)
    assert own.checked("audio-output", name) == ("audio-output", name)
