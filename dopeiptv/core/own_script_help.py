"""The words about dopeIPTV scripts: the help, made from the language's own
tables so that it never says anything else than what works, and the examples
that come with the app."""
from __future__ import annotations

from typing import NamedTuple

from .own_script import COMMANDS, EVENTS, MAX_NEST, TERMS, TIMES, VALUES, _plain
from .own_script_run import MAX_STEPS, MOST_CHANNELS, MOST_COMMANDS
from .own_words import say

#: What a value says, in the order of own_script.VALUES.
_ABOUT = {
    "channel": ("kanalens namn", "the channel's name"),
    "programme": ("det som sänds just nu", "what is on now"),
    "title": ("namnet på det som spelas", "the name of what plays"),
    "source": ("källans namn", "the source's name"),
    "kind": ("direktsänt, film, avsnitt, fil eller radio", "live, movie, episode, file or radio"),
    "volume": ("0 till 100, eller mer", "0 to 100, or more"),
    "position": ("sekunder in i det som spelas", "seconds into what plays"),
    "length": ("hela längden i sekunder, 0 för direktsänt", "the whole length in seconds, 0 for live"),
    "clock": ("tiden, som 20:15", "the time, such as 20:15"),
    "hour": ("0 till 23", "0 to 23"),
    "minute": ("0 till 59", "0 to 59"),
    "weekday": ("måndag till söndag", "monday to sunday"),
    "fault": ("vems felet är när bilden väntar: uppkopplingen, servern, strömmen, datorn eller kontot. Tomt när allt är bra",
              "whose the trouble is while the picture waits: connection, server, stream, computer or account. Empty when all is well"),
    "playing": ("på medan något spelas", "on while something plays"),
    "paused": ("på medan det är pausat", "on while paused"),
    "private": ("på i privat läge", "on while viewing privately"),
    "fullscreen": ("på i helskärm", "on in full screen"),
    "tv": ("på i TV-läget", "on in TV mode"),
    "recording": ("på medan något spelas in", "on while something is recorded"),
}


def help_text() -> str:
    """All of the language on one page."""
    def phrases(table: tuple) -> list[str]:
        return ["  " + _plain(say(p.sv, p.en)) for p in table]

    def values() -> list[str]:
        out = []
        for id, (words, _own) in VALUES.items():
            english = words[-1]
            out.append(f"  {say(words[0], english)}: {say(*_ABOUT[id])}")
        return out

    every, when = say("varje", "every"), say("när", "when")
    return "\n".join([
        say("Ett skript säger: när något händer, om något stämmer, gör något. Det skrivs på svenska eller engelska.",
            "A script says: when something happens, if something holds, do something. It is written in English or Swedish."),
        "",
        say('när kanalen byts, om klockan är mellan 22:00 och 06:00 gör sätt volymen till 30',
            'when the channel changes, if clock is between 22:00 and 06:00 do set the volume to 30'),
        "",
        say("Flera saker skrivs på var sin rad och avslutas med slut:", "Several things go on lines of their own, ended with end:"),
        "",
        *say('när strömmen blir svag\n  vänta 5 sekunder\n  om felet är servern\n    visa "Tjänsten har problem"\n  annars\n    visa "Det hackar"\n  slut\nslut',
             'when the stream gets weak\n  wait 5 seconds\n  if fault is server\n    show "The provider has trouble"\n  else\n    show "It stutters"\n  end\nend').split("\n"),
        "", say("NÄR", "WHEN"),
        *(f"  {when} {p.strip()}" for p in phrases(EVENTS)),
        *dict.fromkeys(f"  {every} {p.strip()}" for p in phrases(TIMES)),
        "", say("GÖR", "DO"), *phrases(COMMANDS),
        say("  upprepa 3 gånger … slut", "  repeat 3 times … end"),
        "", say("VÄRDEN", "VALUES"), *values(),
        say("  Veckodagar: ", "  Weekdays: ") + ", ".join(say(*TERMS[d][:2]) for d in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")),
        "", say("JÄMFÖRA OCH RÄKNA", "COMPARE AND CALCULATE"),
        say('  är, är inte, är större än, är mindre än, är minst, är högst, är mellan … och …, innehåller, börjar med',
            '  is, is not, is more than, is less than, is at least, is at most, is between … and …, contains, starts with'),
        say("  och, eller, inte, parenteser, + - * /. Med + sätts också texter ihop: \"Nu: \" + programmet",
            "  and, or, not, brackets, + - * /. + also joins texts: \"Now: \" + programme"),
        "", say("EGNA VÄRDEN", "VALUES OF YOUR OWN"),
        say("  Skriv överst: låt försök vara 0. Ändra senare: låt försök vara försök + 1. De börjar om när appen startas.",
            "  Write at the top: let tries be 0. Change later: let tries be tries + 1. They begin anew when the app starts."),
        "", say("BRA ATT VETA", "GOOD TO KNOW"),
        say("  # börjar en kommentar. Flera saker på en rad har komma emellan.", "  # begins a comment. Several things on one line have commas between."),
        say("  Händer samma sak igen medan skriptet väntar börjar den delen om från början.",
            "  When the same thing happens again while the script waits, that part begins anew."),
        say("  \"kanalen byts\" gäller också den första kanalen, men inte när samma kanal kopplar upp sig igen.",
            "  \"the channel changes\" is the first channel too, but not the same channel connecting again."),
        say("  I TV-läget svarar bara tangenter med Ctrl eller Alt.", "  In TV mode only keys with Ctrl or Alt answer."),
        say("  Ett skript kan inte läsa filer, nå nätet, starta program eller se adresser och inloggningar.",
            "  A script cannot read files, reach the network, start programs or see addresses and logins."),
        say("  I privat läge är kanal, program, titel och källa tomma.", "  While viewing privately, channel, programme, title and source are empty."),
        say(f"  Gränser: {MAX_STEPS} steg utan vänta, {MOST_COMMANDS} saker på 10 sekunder, {MOST_CHANNELS} kanalbyten i minuten, {MAX_NEST} nivåer. "
            "Det skript som går över stängs av, och säger varför.",
            f"  Limits: {MAX_STEPS} steps without a wait, {MOST_COMMANDS} things in 10 seconds, {MOST_CHANNELS} channel changes a minute, {MAX_NEST} levels. "
            "A script that goes over is turned off, and says why."),
    ])


class Example(NamedTuple):
    name: tuple[str, str]
    code: tuple[str, str]


EXAMPLES = (
    Example(("Lägre ljud på natten", "Lower sound at night"), (
        '''# Byter du kanal sent sänks volymen, om den är högre än 40.
när kanalen byts, om klockan är mellan 22:30 och 06:00 och volymen är större än 40
  sätt volymen till 40
  visa "Nattvolym"
slut
''', '''# Changing channel late lowers the volume, if it is above 40.
when the channel changes, if clock is between 22:30 and 06:00 and volume is more than 40
  set the volume to 40
  show "Night volume"
end
''')),
    Example(("Säg vems felet är när det hackar", "Say whose fault the stutter is"), (
        '''# Säger till bara om det varar mer än tre sekunder.
när strömmen blir svag
  vänta 3 sekunder
  om felet är "" gör sluta här
  om felet är uppkopplingen
    visa "Din uppkoppling räcker inte till"
  annars om felet är kontot
    visa "Kontot används på för många ställen"
  annars
    visa "Problemet ligger hos " + felet
  slut
slut

när strömmen är tillbaka gör logga "Tillbaka"
''', '''# Speaks up only if it lasts more than three seconds.
when the stream gets weak
  wait 3 seconds
  if fault is "" then stop here
  if fault is connection
    show "Your connection is not enough"
  else if fault is account
    show "The account is in use in too many places"
  else
    show "The trouble is with: " + fault
  end
end

when the stream is back do log "Back"
''')),
    Example(("Reservkanal när en kanal inte går", "Spare channel when one does not play"), (
        '''# Byt namnen till två av dina kanaler. Provar reserven en gång.
låt reserv vara "Kanal 1 SD"

när uppspelningen misslyckas, om kanalen är "Kanal 1 HD"
  visa "Byter till " + reserv
  vänta 2 sekunder
  byt till kanal reserv
slut
''', '''# Put in the names of two of your channels. Tries the spare once.
let spare be "Channel 1 SD"

when playback fails, if channel is "Channel 1 HD"
  show "Switching to " + spare
  wait 2 seconds
  switch to channel spare
end
''')),
    Example(("Släpp förbindelsen efter lång paus", "Let go of the connection after a long pause"), (
        '''# Många tjänster tillåter bara en förbindelse. Den ska inte hållas i onödan.
när spelaren pausas, om sorten är direktsänt
  vänta 30 minuter
  om pausad
    stoppa
    visa "Stoppades efter en halvtimmes paus"
  slut
slut
''', '''# Many providers allow one connection. It should not be held for nothing.
when the player pauses, if kind is live
  wait 30 minutes
  if paused
    stop
    show "Stopped after half an hour's pause"
  end
end
''')),
    Example(("Nyheterna på vardagar", "The news on weekdays"), (
        '''# Byter bara om något redan spelas, och aldrig mitt i en film.
varje vardag klockan 19:30, om spelar och sorten är direktsänt och inte spelar-in
  visa "Nyheterna börjar. Byter om 10 sekunder"
  vänta 10 sekunder
  byt till kanal "Kanal 1 HD"
slut
''', '''# Switches only if something plays already, and never in the middle of a film.
every weekday at 19:30, if playing and kind is live and not recording
  show "The news begins. Switching in 10 seconds"
  wait 10 seconds
  switch to channel "Channel 1 HD"
end
''')),
    Example(("Hoppa förbi förtexter och reklam", "Skip titles and adverts"), (
        '''när tangenten "Ctrl+Alt+Right" trycks
  hoppa framåt 85 sekunder
  visa "85 sekunder framåt"
slut
''', '''when the key "Ctrl+Alt+Right" is pressed
  skip forward 85 seconds
  show "85 seconds on"
end
''')),
    Example(("Spela in en halvtimme från menyn", "Record half an hour from the menu"), (
        '''# Valet ligger i spelarens meny. Inspelningen går genom appens vanliga koll.
när menyvalet "Spela in 30 minuter" väljs, om spelar
  spela in 30 minuter
slut

när inspelningen blir klar gör visa "Inspelningen är klar"
när inspelningen misslyckas gör visa "Inspelningen misslyckades"
''', '''# The item is in the player's menu. The recording goes by the app's usual checks.
when the menu item "Record 30 minutes" is chosen, if playing
  record 30 minutes
end

when the recording finishes do show "The recording is done"
when the recording fails do show "The recording failed"
''')),
    Example(("Större undertexter i TV-läget", "Bigger subtitles in TV mode"), (
        '''när tv-läget slås på gör ställ in text-size till 1,4
när kanalen byts, om tv-läget gör ställ in text-size till 1,4
när tv-läget stängs av gör återställ text-size
''', '''when tv-mode turns on do set text-size to 1.4
when the channel changes, if tv-mode do set text-size to 1.4
when tv-mode turns off do reset text-size
''')),
)
