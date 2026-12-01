"""How big the places draw what they show (core/view_size.py): one set of
steps on TV, Movies and Series, Medium what each looked like before; TV's
old Compact / Airy read once as Medium / Large; TV mode's posters a choice
of their own."""
from __future__ import annotations

from dopeiptv.core import view_size as vs


class S(dict):
    def value(self, key, default=None):
        return self.get(key, default)


def test_four_steps_and_medium_by_default():
    assert vs.SIZES == ("small", "medium", "large", "xlarge")
    assert vs.valid("large") == "large"
    for bad in ("", "huge", None, 3, "Medium"):
        assert vs.valid(bad) == "medium"


def test_medium_is_what_the_places_looked_like_before():
    # Posters and 16:9 cards: the grid's old narrowest card.
    assert vs.card_min("medium", "poster") == 150
    assert vs.card_min("medium", "wide") == 220
    assert vs.list_scale("medium") == 1.0
    # TV: Medium the compact rows and the grid's medium tiles.
    assert vs.tv_row_density("medium") == "compact"
    assert vs.tv_grid_level("medium") == "medium"


def test_each_step_larger_than_the_one_before():
    for picture in ("poster", "wide"):
        mins = [vs.card_min(s, picture) for s in vs.SIZES]
        assert mins == sorted(mins) and len(set(mins)) == 4
    scales = [vs.list_scale(s) for s in vs.SIZES]
    assert scales == sorted(scales) and len(set(scales)) == 4
    assert [vs.tv_row_density(s) for s in vs.SIZES] == ["small", "compact", "airy", "xlarge"]
    assert [vs.tv_grid_level(s) for s in vs.SIZES] == ["compact", "medium", "large", "xlarge"]


def test_large_rows_put_the_next_programme_under_the_bar():
    assert not vs.two_line("small") and not vs.two_line("compact")
    assert vs.two_line("airy") and vs.two_line("xlarge")


def test_tvs_size_carries_the_old_switch_over_without_writing():
    assert vs.tv_size(S()) == "medium"
    assert vs.tv_size(S(tv_density="compact")) == "medium"
    old = S(tv_density="airy")
    assert vs.tv_size(old) == "large"
    assert old == {"tv_density": "airy"}               # nothing written by reading
    # The person's own choice wins over the old switch.
    assert vs.tv_size(S(tv_density="airy", tv_size="small")) == "small"
    assert vs.tv_size(S(tv_size="nonsense", tv_density="airy")) == "large"


def test_movies_and_series_share_one_size():
    assert vs.poster_size(S()) == "medium"
    assert vs.poster_size(S(poster_size="xlarge")) == "xlarge"
    assert vs.poster_size(S(poster_size="huge")) == "medium"


def test_tv_modes_posters_step_round():
    assert vs.tv_mode_size(S()) == "normal"
    assert vs.tv_mode_size(S(tv_poster_size="larger")) == "larger"
    assert vs.tv_mode_size(S(tv_poster_size="x")) == "normal"
    assert vs.tv_mode_next("smaller") == "normal"
    assert vs.tv_mode_next("normal") == "larger"
    assert vs.tv_mode_next("larger") == "smaller"
    assert vs.tv_mode_scale("normal") == 1.0
    assert vs.tv_mode_scale("smaller") < 1.0 < vs.tv_mode_scale("larger")


def test_a_settings_store_that_fails_reads_as_medium():
    class Broken:
        def value(self, *_a, **_k):
            raise RuntimeError("gone")
    assert vs.tv_size(Broken()) == "medium"
    assert vs.poster_size(Broken()) == "medium"
    assert vs.tv_mode_size(Broken()) == "normal"


def test_the_sizes_are_a_profiles_own_and_sync():
    from dopeiptv.core import profiles, sync
    for key in (vs.TV_KEY, vs.POSTER_KEY):
        assert key in profiles.OWN_KEYS, key
        assert key in sync.SETTINGS_ALLOW, key


def test_each_step_is_a_different_grid_on_a_usual_pane():
    """Small and Medium gave the same columns on a narrow pane: the steps
    are far enough apart that each shows its own number of columns."""
    gap = 18                                         # ui/media_cards.GRID_GAP
    for width in range(500, 1600, 5):
        cols = [max(1, (width - 1 + gap) // (vs.card_min(s, "poster") + gap))
                for s in vs.SIZES]
        assert len(set(cols)) == 4, (width, cols)
