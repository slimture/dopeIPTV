"""A programme's broad genre from the categories its guide gives it - for
the guide's colours (ui/epg_grid.py). No Qt.

Eight broad genres (``GENRES``): film, series, sport, news, kids,
documentary, music, and other - a programme whose categories name none of
the first seven. A programme with no category has no genre (None), one
with only an episode number is a series.

The words are a small table of the common XMLTV and DVB content words
(EN 300 468's "Movie / Drama", "News / Current affairs", "Children's /
Youth programmes"...) in the languages the app speaks most - English,
Swedish, Norwegian, Danish, Finnish, German, Dutch, French, Spanish,
Portuguese, Italian, Polish, Turkish, Russian, Greek, Croatian, Serbian
(Latin) - folded as the command palette folds (case and accents do not
count) and matched as whole words, so "Kidnapped" is no programme for
kids. Strong words first in ``ORDER`` (a children's film is kids', a
sports news bulletin sport's); a weak word ("drama", "comedy") only when no
strong one is there.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import Iterable

FILM = "film"
SERIES = "series"
SPORT = "sport"
NEWS = "news"
KIDS = "kids"
DOCUMENTARY = "documentary"
MUSIC = "music"
OTHER = "other"
#: Every genre, as the legend lists them.
GENRES = (FILM, SERIES, SPORT, NEWS, KIDS, DOCUMENTARY, MUSIC, OTHER)
#: Which genre wins when a programme's categories name several.
ORDER = (KIDS, SPORT, NEWS, DOCUMENTARY, MUSIC, FILM, SERIES)

_STRONG: dict[str, tuple[str, ...]] = {
    FILM: ("movie", "movies", "film", "films", "feature", "cinema", "spielfilm", "kinofilm",
           "pelicula", "peliculas", "filme", "filmes", "elokuva", "elokuvat", "spelfilm",
           "langfilm", "fiction", "kino", "фильм", "фильмы", "кино", "ταινια", "ταινιες",
           "telefilm", "speelfilm"),
    SERIES: ("series", "serie", "serien", "serier", "serial", "seriale", "seriál", "sarja",
             "sitcom", "soap", "telenovela", "dizi", "sitkom", "сериал", "сериалы", "σειρα",
             "episode", "episodes", "tvserie", "tvseries", "fernsehserie", "miniseries",
             "miniserie"),
    SPORT: ("sport", "sports", "sporten", "sporting", "deportes", "deporte", "desporto",
            "esporte", "esportes", "sportif", "urheilu", "spor", "football", "soccer",
            "fotboll", "fussball", "futbol", "calcio", "hockey", "ishockey", "tennis", "golf",
            "motorsport", "cycling", "athletics", "boxing", "basketball", "cricket", "rugby",
            "olympics", "спорт", "футбол", "αθλητικα", "σπορ"),
    NEWS: ("news", "nyheter", "nyheder", "nyhetssending", "nachrichten", "nieuws",
           "actualites", "actualite", "information", "informations", "journal", "noticias",
           "noticiero", "informativo", "noticiario", "notizie", "telegiornale", "tg",
           "uutiset", "wiadomosci", "informacje", "haber", "haberler", "vijesti", "vesti",
           "новости", "ειδησεις", "affairs", "aktuellt", "aktuelles", "weather",
           "vader", "wetter", "meteo", "tiempo"),
    KIDS: ("kids", "kid", "children", "childrens", "child", "youth", "barn", "barnprogram",
           "børn", "kinder", "kinderprogramm", "kinderen", "jeugd", "jeunesse", "enfants",
           "enfant", "infantil", "infantiles", "ninos", "bambini", "ragazzi", "lapset",
           "lasten", "dzieci", "cocuk", "djeca", "deca", "детям", "детский", "детские",
           "παιδικα", "animation", "cartoon", "cartoons", "anime", "tecknat", "tegnefilm",
           "zeichentrick", "dessin", "dibujos", "animados", "piirretty", "bajki"),
    DOCUMENTARY: ("documentary", "documentaries", "docu", "dokumentar", "dokumentär",
                  "dokumentaer", "dokumentation", "dokumentarfilm", "documentaire",
                  "documental", "documentario", "documentário", "dokumentti", "dokument",
                  "dokumentalny", "belgesel", "dokumentarni", "документальный",
                  "документальные", "ντοκιμαντερ", "factual", "nature", "natur",
                  "science", "history", "historia", "wildlife"),
    MUSIC: ("music", "musik", "musikk", "muziek", "musique", "musica", "musiikki", "muzyka",
            "muzik", "glazba", "muzika", "музыка", "μουσικη", "concert", "konsert", "konzert",
            "concerto", "opera", "ballet", "ballett", "dance", "tanz"),
}
_WEAK: dict[str, tuple[str, ...]] = {
    SERIES: ("drama", "comedy", "crime", "komedi", "komödie", "comedie", "comedia",
             "commedia", "krimi", "draama", "komedia", "dramat", "драма", "комедия"),
    FILM: ("thriller", "horror", "western", "action", "romance", "scifi", "fantasy",
           "adventure", "skräck", "deckare", "äventyr", "abenteuer", "aventure", "aventura",
           "avventura", "триллер", "ужасы"),
}
_WORD = re.compile(r"\w+")
#: Science fiction is a film's word, not a science programme's.
_SCIFI = re.compile(r"science[\s/-]{0,3}fiction|sci[\s/-]{0,3}fi(?!\w)")


def fold(text: str) -> str:
    """*text* as the table is written: lower case, without accents."""
    text = unicodedata.normalize("NFKD", str(text).casefold())
    return "".join(c for c in text if not unicodedata.combining(c))


def _table(words: dict[str, tuple[str, ...]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for genre, ws in words.items():
        for w in ws:
            out.setdefault(fold(w), genre)
    return out


_STRONG_OF = _table(_STRONG)
_WEAK_OF = _table(_WEAK)


@lru_cache(maxsize=4096)
def _of(categories: tuple[str, ...], episode: bool) -> str | None:
    strong: set[str] = set()
    weak: set[str] = set()
    for c in categories:
        for w in _WORD.findall(_SCIFI.sub("scifi", fold(c)[:200])):
            g = _STRONG_OF.get(w)
            if g is not None:
                strong.add(g)
                continue
            g = _WEAK_OF.get(w)
            if g is not None:
                weak.add(g)
    for found in (strong, weak):
        for g in ORDER:
            if g in found:
                return g
    if categories:
        return SERIES if episode else OTHER
    return SERIES if episode else None


def genre_of(categories: Iterable[str] = (), episode: bool = False) -> str | None:
    """The broad genre of a programme whose guide gives it *categories*
    (*episode*: it has an episode number) - one of GENRES, or None for a
    programme its guide says nothing of."""
    cats = tuple(str(c) for c in categories if c)[:8]
    return _of(cats, bool(episode))


def genre_of_entry(entry: dict) -> str | None:
    """The broad genre of a guide entry (providers/epg.py's, with what
    providers/epg_meta.entry_fields gave it)."""
    cats = entry.get("categories") if isinstance(entry, dict) else None
    return genre_of(cats if isinstance(cats, (tuple, list)) else (),
                    isinstance(entry, dict) and entry.get("episode") is not None)
