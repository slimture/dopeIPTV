"""dopeIPTV scripts: the language, and that running them never takes over."""
import random
import re
import time
from datetime import datetime, timedelta

import pytest

from dopeiptv import i18n
from dopeiptv.core import own_script as lang
from dopeiptv.core import own_script_run as run
from dopeiptv.core.own_script import ScriptError, Term, read
from dopeiptv.core.own_script_help import EXAMPLES, code_of, help_text, name_of
from dopeiptv.core.own_script_store import ON_KEY, ScriptStore


@pytest.fixture(autouse=True)
def _language():
    was = i18n.current_language()
    i18n.set_language("sv")
    yield
    i18n.set_language(was)


class Host:
    def __init__(self):
        self.now, self.done, self.log, self.off = 0.0, [], [], {}
        self.values = {"volume": 50.0, "kind": Term("live"), "channel": "Kanal 1", "paused": False, "playing": True, "fault": ""}
        self.engine = run.Engine(self, lambda: self.now, lambda: datetime(2026, 1, 5, 12) + timedelta(seconds=self.now))
        self.makes = lambda command, given: None

    def value(self, name):
        return self.values.get(name, "")

    def do(self, command, given):
        self.done.append((command, *given))
        return self.makes(command, given)

    def said(self, script, level, text):
        self.log.append((level, text))

    def stopped(self, script, why):
        self.off[script] = why

    def put(self, code, id="a"):
        self.engine.put(id, id, read(code))

    def go(self, seconds=1.0):
        """That much time passes."""
        end = self.now + seconds
        while (wait := self.engine.wanted()) is not None and self.now + wait <= end:
            self.now += wait
            self.engine.pump()
        self.now = end


@pytest.fixture
def host():
    return Host()


def wrong(code):
    with pytest.raises(ScriptError) as e:
        read(code)
    return e.value


# -- the language ------------------------------------------------------------------

def test_both_languages_mean_the_same(host):
    sv = read('när kanalen byts, om volym är större än 30 och inte pausad\n  sätt volymen till 30\n  visa "Hej " + kanal\nslut')
    en = read('when the channel changes, if volume is more than 30 and not paused\n  set the volume to 30\n  show "Hej " + channel\nend')

    def bare(x):
        if isinstance(x, (lang.Expr, lang.Step)):
            return x.op, bare(x.of)
        return [bare(y) for y in x] if isinstance(x, (list, tuple)) else x
    assert [(h.event, bare(h.only_if), bare(h.steps)) for h in sv.handlers] == [(h.event, bare(h.only_if), bare(h.steps)) for h in en.handlers]


@pytest.mark.parametrize("code, line, column, words", [
    ("när kanalen bytts\n pausa", 1, 13, 'väntade jag mig "byts"'),
    ("när kanalen byts\n visa hej", 2, 7, 'vet inte vad "hej" är'),
    ('när kanalen byts\n visa "hej', 2, 7, "saknar"),
    ("när kanalen byts\n om volym > 3\n  pausa", 2, 2, 'saknar "slut"'),
    ("pausa", 1, 1, 'Börja med "när"'),
    ("när kanalen byts\n ställ in timeshift till 3", 2, 11, "nästa kanal"),
    ("när kanalen byts\n låt volym vara 3", 2, 6, "betyder redan något"),
    ('när tangenten "Esc" trycks gör pausa', 1, 15, "Appen behöver"),
    ("varje 1 sekund gör pausa", 1, 1, "från 10 sekunder"),
    ("när kanalen byts\n visa 3 $", 2, 9, "betyder inget"),
    ("när kanalen byts gör slut", 1, 22, "hör till"),
])
def test_what_is_wrong_is_said_with_its_place(code, line, column, words):
    e = wrong(code)
    assert (e.line, e.column) == (line, column), e
    assert words in e.text, e


def test_there_is_no_way_out():
    """No file, network, program, address, login or key: not as a word, and
    not as a setting."""
    for name in ("proxy", "user-agent", "clearkey", "tls-verify", "header:Cookie", "relay", "memory"):
        wrong(f'när kanalen byts gör ställ in {name} till "x"')
    for line in ('öppna "/etc/passwd"', 'hämta "http://example.org"', 'starta "sh"', "visa adress", "visa lösenord", "visa __import__", "visa kanal.__class__"):
        wrong(f"när kanalen byts gör {line}")
    source = " ".join(open(m.__file__, encoding="utf-8").read() for m in (lang, run))
    for bad in ("eval(", "exec(", "__import__", "getattr(self", "import os", "subprocess", "open("):
        assert bad not in source


def test_rubbish_is_an_error_and_never_more():
    rnd = random.Random(1)
    words = [w for p in (*lang.EVENTS, *lang.COMMANDS, *lang.TIMES) for w in f"{p.sv} {p.en}".replace("|", " ").split()]
    words += ["om", "annars", "slut", "\n", "\n", "när", "gör", '"', "(", ")", "-", "+", "3", "20:00", "99:99", "\0", "är", "och", '"x"', ",", "upprepa", "💥"]
    took = 0.0
    for _ in range(3000):
        code = " ".join(rnd.choices(words, k=rnd.randint(0, 40)))
        begun = time.perf_counter()
        try:
            read(code)
        except ScriptError as e:
            assert e.line >= 1 and e.column >= 1 and str(e)
        took = max(took, time.perf_counter() - begun)
    for deep in ("(" * 5000, "- " * 5000, "inte " * 5000, "1+" * 5000):
        wrong(f"när kanalen byts gör visa {deep}")
    wrong("när kanalen byts\n" + "om på\n" * 500)
    wrong("x" * (lang.MAX_CODE + 1))
    assert took < 0.5


def test_the_examples_and_the_help_say_what_works():
    assert 5 <= len(EXAMPLES) <= 8
    for example in EXAMPLES:
        both = []
        for language in ("sv", "en"):
            i18n.set_language(language)
            both.append(read(code_of(example)))
        sv, en = both
        assert [(h.event, h.of, len(h.steps)) for h in sv.handlers if h.event != "menu"] == [(h.event, h.of, len(h.steps)) for h in en.handlers if h.event != "menu"]
        assert sv.may == en.may
    i18n.set_language("en")
    said = {(e.id, name_of(e), code_of(e)) for e in EXAMPLES}
    for language in i18n.LANGUAGES:
        i18n.set_language(language)
        text = help_text()
        assert not re.search(r"[<{}]|(?<!\w)\?own_", text), text
        # The language's own words are English to all but a Swede.
        assert ("when the channel changes" in text) == (language != "sv")
        for example in EXAMPLES:
            code = code_of(example)
            read(code)
            assert not re.search(r"[{}]|\?own_", code + name_of(example)), code
            assert language == "en" or example.id == "text" or (example.id, name_of(example), code) not in said
    i18n.set_language("sv")
    for table, frame in ((lang.EVENTS, "when {} do pause"), (lang.TIMES, "every {} do pause"), (lang.COMMANDS, "when the app starts do {}")):
        for phrase in table:
            for text in (phrase.sv, phrase.en):
                text = lang._plain(text).replace("5 sekund", "50 sekund").replace("5 second", "50 second")
                for a, b in (("inställning", "text-size"), ("setting", "text-size"), ("…", "3"), ("namn", "sak"), ("name", "thing")):
                    text = text.replace(f"{a} ", f"{b} ").replace(f" {a}", f" {b}") if '"' not in text else text
                read(frame.format(text))


def test_the_person_is_told_what_it_can_do():
    p = read('varje dag klockan 20:00 gör byt till kanal "X"\nnär tangenten "F8" trycks gör spela in 5 minuter\nnär kanalen byts gör visa kanal')
    said = " / ".join(p.abilities())
    for word in ("byta kanal", "spela in", "visa text", "se vad du tittar på", "av sig själv", '"F8"'):
        assert word in said
    assert read("när kanalen byts gör pausa").abilities() == ["pausa, spela, stoppa och hoppa"]


# -- running -----------------------------------------------------------------------

def test_when_if_do(host):
    host.put('låt n vara 0\nnär kanalen byts\n låt n vara n + 1\n om n är minst 2 och kanal börjar med "kanal" gör visa "n=" + n * 1,5 annars logga "än"\nslut')
    host.engine.event("channel")
    host.go()
    host.engine.event("channel")
    host.engine.event("paused")
    host.go()
    assert host.done == [("show", "n=3")]
    assert host.log == [("log", "än")]


def test_waiting_and_starting_anew(host):
    host.put("när spelaren pausas\n vänta 30 minuter\n om pausad gör stoppa\nslut")
    host.values["paused"] = True
    host.engine.event("paused")
    host.go(1000)
    host.engine.event("paused")                 # again: the wait begins anew
    host.go(1000)
    assert host.done == []
    host.go(900)
    assert host.done == [("stop",)]


def test_every_day_at_and_every(host):
    host.put("varje vardag klockan 20:00 gör visa 1\nvarje söndag klockan 09:00 gör visa 7\nvarje 10 minuter gör logga minut")
    host.go(7 * 86_400)
    assert [d[1] for d in host.done] == [1, 1, 1, 1, 1, 7]
    assert len(host.log) == 7 * 144
    host.done.clear()
    host.now += 8.5 * 3600                      # the computer slept past 20:00
    host.engine.pump()
    assert host.done == []


def test_over_midnight(host):
    host.put("när kanalen byts, om klockan är mellan 22:00 och 06:00 gör visa timme")
    for _ in range(24):
        host.engine.event("channel")
        host.go(3600)
    assert sorted(d[1] for d in host.done) == [0, 1, 2, 3, 4, 5, 22, 23]


def test_a_circle_is_stopped_and_says_why(host):
    host.makes = lambda command, given: host.engine.event("volume") and None if command == "volume" else None
    host.put("när volymen ändras gör vänta 1 sekund, sätt volymen till 10", "a")
    host.put("när volymen ändras gör vänta 2 sekunder, sätt volymen till 20", "b")
    host.put("när kanalen byts gör sätt volymen till 5", "innocent")
    host.engine.event("channel")
    host.go(120)
    assert "i en cirkel" in host.off["a"] and "innocent" not in host.off
    assert len(host.done) < 80


def test_a_long_chain_of_different_scripts_is_no_circle(host):
    """Seven that each set the next one going, once: nobody comes round."""
    host.makes = lambda command, given: host.engine.event("volume") and None if command == "volume" else None
    for i in range(7):
        host.put(f"när volymen ändras, om volym är {i} gör sätt volymen till {i + 1}", str(i))
    host.values["volume"] = 0.0
    host.makes = lambda command, given: (host.values.update(volume=given[0]), host.engine.event("volume"))[0]
    host.engine.event("volume")
    host.go(60)
    assert host.values["volume"] == 7.0 and len(host.off) == 0


def test_a_channel_circle_ends_before_the_account_does(host):
    host.makes = lambda command, given: host.engine.event("failed") and None
    host.put("när uppspelningen misslyckas gör nästa kanal")
    host.engine.event("failed")
    host.go(60)
    assert "a" in host.off and len(host.done) <= run.MOST_CHANNELS


def test_floods_and_endless_work_are_stopped(host):
    host.put("när kanalen byts\n upprepa 1000 gånger\n  visa 1\n slut\nslut", "flood")
    host.put("när kanalen byts\n upprepa 1000 gånger\n  upprepa 1000 gånger\n   låt x vara 1\n  slut\n slut\nslut", "endless")
    host.engine.event("channel")
    host.go(60)
    assert "Lägg in vänta" in host.off["flood"] and "för länge" in host.off["endless"]
    assert len(host.done) <= run.MOST_COMMANDS
    host.put("varje 10 sekunder gör nästa kanal\nvarje 11 sekunder gör nästa kanal")
    host.go(600)
    assert "Tjänsten" in host.off["a"]


def test_things_stay_small(host):
    host.put('låt t vara "0123456789"\nnär kanalen byts\n upprepa 500 gånger\n  låt t vara t + t\n slut\nslut')
    host.engine.event("channel")
    host.go()
    assert "för lång" in host.log[0][1]
    host.put("låt t vara 9\nnär kanalen byts\n upprepa 500 gånger\n  låt t vara t * t\n slut\nslut")
    host.engine.event("channel")
    host.go()
    assert "för stort" in host.log[1][1]


def test_errors_say_the_line_and_five_in_a_row_are_enough(host):
    host.put('när kanalen byts\n visa 1\n visa 1 / 0\nslut')
    for _ in range(5):
        host.engine.event("channel")
        host.go()
    assert host.log[0] == ("error", "Rad 3: Det går inte att dela med noll.")
    assert "5 gånger i rad" in host.off["a"]


def test_the_window_is_held_a_few_ms_at_most(host):
    """Fifty scripts that only calculate, all at once."""
    for i in range(50):
        host.put("när kanalen byts\n upprepa 1000 gånger\n  upprepa 1000 gånger\n   låt x vara (1 + 2) * 3 - 4\n  slut\n slut\nslut", str(i))
    host.engine.event("channel")
    held = []
    while host.engine.wanted() is not None:
        begun = time.thread_time()              # this thread's own work: the machine may be busy
        host.engine.pump()
        held.append(time.thread_time() - begun)
        host.now += run.REST
    assert len(host.off) == 50
    held.sort()
    assert held[int(len(held) * 0.99)] < 0.004, held[-5:]


def test_a_command_that_comes_back_into_the_engine(host):
    """A question the app asks runs the window's loop inside the command."""
    host.makes = lambda command, given: host.engine.drop("a") or host.engine.pump() and None
    host.put("när kanalen byts gör pausa, stoppa")
    host.engine.event("channel")
    host.go()
    assert host.done == [("pause",)]


def test_try_runs_one_part_only(host):
    program = read("när kanalen byts, om av gör visa 1\nvarje 10 sekunder gör visa 2")
    host.engine.test("try", "try", program, 0)
    host.go(60)
    assert host.done == [("show", 1.0)]


# -- the store ---------------------------------------------------------------------

class Kept(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):
        self[key] = value


def test_a_script_is_off_until_turned_on_and_when_its_text_changes():
    settings = Kept()
    store = ScriptStore(settings)
    one = store.add("Ett", "när kanalen byts gör pausa")
    assert not store.is_on(one)
    store.turn(one.id, True)
    assert store.is_on(store.get(one.id))
    assert store.is_on(store.change(one.id, "Nytt namn", one.code))
    assert not store.is_on(store.change(one.id, "Ett", one.code + "\n"))
    store.turn(one.id, True)
    del settings[ON_KEY]                                # as from a backup
    assert not store.is_on(store.get(one.id))
    store.remove(one.id)
    assert store.all() == []


@pytest.mark.parametrize("rubbish", ["", "x", "[1, {}, null]", '{"a": 1}', "[" * 100_000, '[{"id": 1, "name": 2, "code": 3}]', None, 7])
def test_rubbish_in_the_settings_is_no_script(rubbish):
    assert ScriptStore(Kept(own_scripts=rubbish, own_scripts_on=rubbish)).all() == []


def test_what_is_on_stays_out_of_backups():
    from dopeiptv.core import backup
    assert ON_KEY in backup._LEFT_OUT


@pytest.mark.parametrize("hidden", ["\x85", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e"])
def test_nothing_runs_from_what_looks_like_a_comment(hidden):
    """The editor shows one line there, so the script from somebody else
    that did it was read as harmless."""
    from dopeiptv.core import own_settings
    assert read(f"när kanalen byts\n# sänker ljudet {hidden} byt till kanal 5\npausa\nslut").may == {"play"}
    assert own_settings.parse(f"# bara text {hidden} speed = 2").of(None) == {}
    assert own_settings.translate(f"# only text {hidden} speed=2").lines == []


def test_every_line_end_an_editor_writes_counts():
    for end in ("\n", "\r\n", "\r", "\u2028", "\u2029"):
        assert wrong(end.join(("när kanalen byts", "", "pausa", "bogus", "slut"))).line == 4
