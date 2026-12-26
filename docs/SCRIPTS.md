# Player settings and scripts

Two pages under Settings > Nerd, in place of mpv.conf, free mpv options and
mpv scripts. Both are text, written with English or Swedish words, and count
only while Nerd is on. The pages, the help and the messages are in every
language of the app; the words to write are shown in English there (in a
Swedish app in Swedish), and both are always read. The app's own help on each page is the full reference; it is made from
the same tables the code runs on (`core/own_settings.py`, `core/own_script.py`).

## Player settings

    text-size = 1.2            # for everything

    [movie]
    audio-language = eng, swe

    [source: My provider]
    deinterlace = no

    [channel: Channel 1 HD]
    audio-delay = 0.15

- One `name = value` a line; `#` begins a comment, at the start of a line or
  after a space.
- Headings: `[all]`, `[live]`, `[movie]`, `[episode]`, `[local file]`,
  `[radio]`, `[source: name]`, `[channel: name]` (Swedish: `[allt]`,
  `[direktsänt]`, `[film]`, `[avsnitt]`, `[lokal fil]`, `[radio]`,
  `[källa: namn]`, `[kanal: namn]`).
- The most exact wins: channel, source, kind, everything. An empty value is
  the usual one.
- They are laid on the player as a stream opens (`media/own_player.py`). What
  the person changes with a control while it plays counts until the next
  stream.
- "Open in its own window" is a process of its own: the app gives it the
  settings that count for that stream, and no others. Scripts never run there.
- Addresses, logins, keys, the proxy and certificate checks cannot be set
  (`NOT_HERE`). A new setting in the player must be put in `CHOICES` or
  `NOT_HERE`; `tests/test_own_settings.py` fails until it is. One that an
  older player lacks is in `NEWER`: the test is then skipped and says which,
  and the page says so too.

## Scripts

    when the channel changes, if clock is between 22:30 and 06:00 and volume is more than 40
      set the volume to 40
      show "Night volume"
    end

- `when <event>` or `every <time>`, an optional `if`, then commands on lines
  of their own up to `end`, or after `do` on the same line.
- Values of one's own: `let tries be 0`, at the top or in a handler.
- The same thing happening again while a handler waits starts it anew.
- A key without Ctrl or Alt does nothing in TV mode, whose keys are its own.

What a script can do is the tables `EVENTS`, `VALUES` and `COMMANDS` and
nothing else: there is no file, network, program, address, login or key in
them, and nothing is handed to Python to run. Commands go the way of the
media keys and the phone remote (`ui/mw_scripts.py`), with their questions
and guards; a recording is always of the stream that plays, never a second
connection. While viewing privately the channel, programme, title and source
are empty.

A script is off until the person has seen what it can do and turned it on,
and again after a restored backup or a change that lets it do more.

Limits (`core/own_script_run.py`): slices of about a millisecond on the
window's thread, 12 ms apart; 20 000 steps without a wait; 30 commands in 10
seconds; 10 channel changes a minute; five errors in a row; scripts that set
each other going in a circle. A script that goes over is turned off, and says
why.
