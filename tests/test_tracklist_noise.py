"""Lines that look like tracks but are not, and bare track numbers, modelled on real YouTube descriptions."""
from mixgrab.tracklist import _from_youtube, parse_block


def labels(text):
    return [t.label for t in parse_block(text)]


def titles(title, description="", chapters=()):
    info = {"title": title, "description": description, "duration": 3000,
            "chapters": [{"title": c, "start_time": i * 200, "end_time": i * 200 + 200} for i, c in enumerate(chapters)]}
    return [t.title for t in _from_youtube("u", info, lambda *a: None).tracks]


def test_band_credits_are_not_tracks():
    assert labels("Tibor Domokos – synths\nAnna Example – vocals, flute\nPeter Example – bass guitar & drums\n"
                  "Someone Else – Tuatara\nMastering - Studio Example") == []


def test_credits_next_to_a_tracklist_are_left_out():
    songs = [f"Artist {c} - Song {c}" for c in "ABCD"]
    assert labels("\n".join(songs + ["Mastering - Someone", "Artwork by - Someone"])) == songs


def test_one_song_named_after_an_instrument_stays():
    assert labels("A - Drums\nB - Song\nC - Other") == ["A - Drums", "B - Song", "C - Other"]
    assert len(labels("0:00 A - Drums\n3:00 B - Bass\n6:00 C - Voice")) == 3      # with times it is a tracklist


def test_release_line_is_not_a_track():
    assert labels("Hinkstep - Open Heart, released February 14, 2023, Mystic Sound Records\nA - B\nC - D") == \
        ["A - B", "C - D"]
    assert labels("A - Released\nB - Unreleased 2020") == ["A - Released", "B - Unreleased 2020"]


def test_bare_track_numbers_are_dropped():
    want = ["Calendar of Life", "Second", "Third"]
    assert titles("Samo Zoko - Adventures of Hope", chapters=["1 Calendar of Life", "2 Second", "3 Third"]) == want
    assert titles("Samo Zoko - Adventures of Hope", "0:00 1 Calendar of Life\n5:00 2 Second\n9:00 3 Third") == want
    ten = [f"{i:02d} Song {'ABCDEFGHIJ'[i - 1]}" for i in range(1, 10)] + ["10 Jinn's Touch"]
    assert titles("Noor - Can You Ride a Camel?", chapters=ten)[-1] == "Jinn's Touch"
    assert labels("1 A - X\n2 B - Y\n3 50 Cent - Z") == ["A - X", "B - Y", "50 Cent - Z"]


def test_numbers_that_belong_to_a_name_stay():
    assert titles("Band - Album", chapters=["Intro", "7 Seconds", "99 Problems"]) == ["Intro", "7 Seconds", "99 Problems"]
    assert labels("50 Cent - In Da Club\nA - B\nC - D")[0] == "50 Cent - In Da Club"


def test_a_real_line_up():
    """The description of an album video, as published."""
    assert labels("""https://operentzia.bandcamp.com/album/tuatara-psylosophy
Óperentzia - Tuatara Psylosophy crew:

Gábor Bánházi - drums, hangdrum, electronica
Tibor Domokos - synths

Guests:
Dávid Teremi - bassguitar
Gábor Biksi - bassguitar
Miklós Paizs - fuyara, khoomei throat singing
Gergely Császári - guitar, clarinet
Márton Bakai - violin
Tomi Hosszú - bass synth
Szabolcs Máté - synths
Mag Instruments - Hangdrum

cover: Leszek Kostuj
recordings: Gabor Banhazi and Tibor Domokos
mixing, mastering: Gabor Banhazi- Zengőkert studio""") == []


def test_a_real_album_with_a_release_line():
    got = labels("""Hinkstep - Open Heart, released February 14, 2023, Mystic Sound Records.
Hinkstep is back with his Nordic narration. The album includes the original tracks and remixes made by Mystic Sound residents.
1. Hinkstep - Open Heart
2. Hinkstep - Chasing The Dragon
3. Hinkstep - Lucky
4. Hinkstep - Eyes Goodbye
5. Hinkstep - Chasing The Dragon (Chronos Remix)
6. Hinkstep - Lucky (Dreaming Cooper Remix)
7. Hinkstep - Open Heart (Jeremy's Aura Remix)""")
    assert len(got) == 7 and got[0] == "Hinkstep - Open Heart" and got[-1].endswith("(Jeremy's Aura Remix)")
