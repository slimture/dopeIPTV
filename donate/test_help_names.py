"""tools/help_names.py: a name the app words anew in a language follows in
that language's help answers - and nothing else does."""

import importlib.util
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("help_names", os.path.join(ROOT, "tools", "help_names.py"))
names = importlib.util.module_from_spec(spec)
spec.loader.exec_module(names)

WAS = {"Settings": {"Inställningar"}, "Guide": {"Guide"}, "Picture &amp; sound": {"Bild &amp; ljud"}}
NOW = {"Settings": {"Inställningar"}, "Guide": {"Tablå"}, "Picture &amp; sound": {"Bild och ljud"}}


def test_a_new_name_follows_wherever_it_stands_in_the_sentence():
    en = "Open <b>Settings → Guide</b>, then <b>Picture &amp; sound</b>. The guide."
    sv = "<b>Bild &amp; ljud</b> sist; först <b>Inställningar → Guide</b>. Guide som ord."
    new, done = names.renamed(en, sv, WAS, NOW)
    assert new == "<b>Bild och ljud</b> sist; först <b>Inställningar → Tablå</b>. Guide som ord."
    assert sorted(done) == [("Bild &amp; ljud", "Bild och ljud"), ("Guide", "Tablå")]


def test_what_the_english_does_not_name_or_the_app_says_in_two_ways_stays():
    assert names.renamed("<b>Settings</b>", "<b>Guide</b>", WAS, NOW) == ("<b>Guide</b>", [])
    two = dict(NOW, Guide={"Tablå", "Programguide"})
    assert names.renamed("<b>Guide</b>", "<b>Guide</b>", WAS, two)[1] == []
    both = dict(NOW, Guide={"Guide", "Tablå"})
    assert names.renamed("<b>Guide</b>", "<b>Guide</b>", WAS, both)[1] == []
