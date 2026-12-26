"""The words about dopeIPTV scripts: the help, made from the language's own
tables so that it never says anything else than what works, and the examples
that come with the app."""
from __future__ import annotations

import re
from typing import NamedTuple

from ..i18n import tr
from .own_script import COMMANDS, EVENTS, MAX_NEST, TERMS, TIMES, VALUES, WEEKDAYS, _plain
from .own_script_run import MAX_STEPS, MOST_CHANNELS, MOST_COMMANDS
from .own_words import written


def _terms(*ids: str) -> str:
    return ", ".join(written(*TERMS[id][:2]) for id in ids)


def _about(id: str) -> str:
    """What the value *id* says."""
    if id == "kind":
        return _terms("live", "movie", "episode", "local", "radio")
    if id == "weekday":
        return tr("own_val_range", least=_terms(WEEKDAYS[0]), most=_terms(WEEKDAYS[-1]))
    if id in ("hour", "minute"):
        return tr("own_val_range", least="0", most="23" if id == "hour" else "59")
    return tr(f"own_about_{id}", example="20:15", words=_terms("line", "server", "stream", "slow", "account"))


def help_text() -> str:
    """All of the language on one page."""
    def phrases(table: tuple) -> list[str]:
        return ["  " + _plain(written(p.sv, p.en)) for p in table]

    every, when = written("varje", "every"), written("när", "when")
    now, trouble, stutter = tr("own_h_now"), tr("own_h_provider"), tr("own_h_stutter")
    return "\n".join([
        tr("own_h_intro"),
        "",
        written("när kanalen byts, om klockan är mellan 22:00 och 06:00 gör sätt volymen till 30",
                "when the channel changes, if clock is between 22:00 and 06:00 do set the volume to 30"),
        "",
        tr("own_h_lines", end=written("slut", "end")),
        "",
        written(f'när strömmen blir svag\n  vänta 5 sekunder\n  om felet är servern\n    visa "{trouble}"\n  annars\n    visa "{stutter}"\n  slut\nslut',
                f'when the stream gets weak\n  wait 5 seconds\n  if fault is server\n    show "{trouble}"\n  else\n    show "{stutter}"\n  end\nend'),
        "", tr("own_h_when"),
        *(f"  {when} {p.strip()}" for p in phrases(EVENTS)),
        *dict.fromkeys(f"  {every} {p.strip()}" for p in phrases(TIMES)),
        "", tr("own_h_do"), *phrases(COMMANDS),
        written("  upprepa 3 gånger … slut", "  repeat 3 times … end"),
        "", tr("own_h_values"),
        *(f"  {written(words[0], words[-1])}: {_about(id)}" for id, (words, _own) in VALUES.items()),
        "  " + tr("own_h_weekdays", days=_terms(*WEEKDAYS)),
        "", tr("own_h_compare"),
        written("  är, är inte, är större än, är mindre än, är minst, är högst, är mellan … och …, innehåller, börjar med",
                "  is, is not, is more than, is less than, is at least, is at most, is between … and …, contains, starts with"),
        "  " + tr("own_h_signs", words=written("och, eller, inte", "and, or, not"),
                  example=written(f'"{now} " + programmet', f'"{now} " + programme')),
        "", tr("own_h_own"),
        "  " + tr("own_h_let", first=written("låt försök vara 0", "let tries be 0"),
                  later=written("låt försök vara försök + 1", "let tries be tries + 1")),
        "", tr("own_h_know"),
        "  " + tr("own_h_comment"),
        "  " + tr("own_h_again"),
        "  " + tr("own_h_first", event=written("kanalen byts", "the channel changes")),
        "  " + tr("own_h_tv_keys"),
        "  " + tr("own_h_never"),
        "  " + tr("own_h_private"),
        "  " + tr("own_h_limits", steps=MAX_STEPS, wait=written("vänta", "wait"), commands=MOST_COMMANDS,
                  channels=MOST_CHANNELS, levels=MAX_NEST),
    ])


class Example(NamedTuple):
    """A script that comes with the app: own_ex_<id> is its name, and each
    {word} in it own_ex_<id>_<word> - a comment, or a text it shows."""

    id: str
    sv: str
    en: str


def name_of(example: Example) -> str:
    return tr(f"own_ex_{example.id}")


def code_of(example: Example) -> str:
    """The script itself, its comments and texts in the app's language."""
    return re.sub(r"\{(\w+)\}", lambda m: tr("own_ex_channel") if m[1] == "channel" else tr(f"own_ex_{example.id}_{m[1]}"),
                  written(example.sv, example.en))


EXAMPLES = (
    Example("night", '''# {note}
när kanalen byts, om klockan är mellan 22:30 och 06:00 och volymen är större än 40
  sätt volymen till 40
  visa "{say}"
slut
''', '''# {note}
when the channel changes, if clock is between 22:30 and 06:00 and volume is more than 40
  set the volume to 40
  show "{say}"
end
'''),
    Example("fault", '''# {note}
när strömmen blir svag
  vänta 3 sekunder
  om felet är "" gör sluta här
  om felet är uppkopplingen
    visa "{line}"
  annars om felet är kontot
    visa "{account}"
  annars
    visa "{other} " + felet
  slut
slut

när strömmen är tillbaka gör logga "{back}"
''', '''# {note}
when the stream gets weak
  wait 3 seconds
  if fault is "" then stop here
  if fault is connection
    show "{line}"
  else if fault is account
    show "{account}"
  else
    show "{other} " + fault
  end
end

when the stream is back do log "{back}"
'''),
    Example("spare", '''# {note}
låt reserv vara "{channel} SD"

när uppspelningen misslyckas, om kanalen är "{channel} HD"
  visa "{say} " + reserv
  vänta 2 sekunder
  byt till kanal reserv
slut
''', '''# {note}
let spare be "{channel} SD"

when playback fails, if channel is "{channel} HD"
  show "{say} " + spare
  wait 2 seconds
  switch to channel spare
end
'''),
    Example("pause", '''# {note}
när spelaren pausas, om sorten är direktsänt
  vänta 30 minuter
  om pausad
    stoppa
    visa "{say}"
  slut
slut
''', '''# {note}
when the player pauses, if kind is live
  wait 30 minutes
  if paused
    stop
    show "{say}"
  end
end
'''),
    Example("news", '''# {note}
varje vardag klockan 19:30, om spelar och sorten är direktsänt och inte spelar-in
  visa "{say}"
  vänta 10 sekunder
  byt till kanal "{channel} HD"
slut
''', '''# {note}
every weekday at 19:30, if playing and kind is live and not recording
  show "{say}"
  wait 10 seconds
  switch to channel "{channel} HD"
end
'''),
    Example("skip", '''när tangenten "Ctrl+Alt+Right" trycks
  hoppa framåt 85 sekunder
  visa "{say}"
slut
''', '''when the key "Ctrl+Alt+Right" is pressed
  skip forward 85 seconds
  show "{say}"
end
'''),
    Example("record", '''# {note}
när menyvalet "{menu}" väljs, om spelar
  spela in 30 minuter
slut

när inspelningen blir klar gör visa "{done}"
när inspelningen misslyckas gör visa "{failed}"
''', '''# {note}
when the menu item "{menu}" is chosen, if playing
  record 30 minutes
end

when the recording finishes do show "{done}"
when the recording fails do show "{failed}"
'''),
    Example("text", '''när tv-läget slås på gör ställ in text-size till 1,4
när kanalen byts, om tv-läget gör ställ in text-size till 1,4
när tv-läget stängs av gör återställ text-size
''', '''when tv-mode turns on do set text-size to 1.4
when the channel changes, if tv-mode do set text-size to 1.4
when tv-mode turns off do reset text-size
'''),
)
