"""Messy tracklist lines on their way to a YouTube / SoundCloud search (pull request 12).

Search results are hand-written dicts in yt-dlp's format, so nothing is fetched."""
import asyncio

import pytest

from mixgrab import engine, youtube
from mixgrab.tracklist import Track, parse_line


def track(line):
    return Track(1, *parse_line(line))


def video(title, channel="Some Channel", duration=240):
    return {"id": title, "title": title, "channel": channel, "duration": duration}


@pytest.fixture
def search(monkeypatch):
    """search(line, *videos): the title find() picks when every query returns these videos (None: no match).
    search.queries lists what was typed into the search box."""
    def run(line, *videos, site="youtube"):
        run.queries = []

        class FakeYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def extract_info(self, query, download):
                run.queries.append(query)
                return {"entries": list(videos)}

        monkeypatch.setattr(youtube.yt_dlp, "YoutubeDL", FakeYDL)
        hit = youtube.find(track(line), site=site)
        return hit and hit["title"]
    return run


@pytest.mark.parametrize("line, cleaned", [
    ("Rihanna - Don't Stop The Music (ID Remix)", "Rihanna - Don't Stop The Music"),
    ("Rihanna - Umbrella (ID)", "Rihanna - Umbrella"),
    ("Rihanna - Umbrella [??? Edit]", "Rihanna - Umbrella"),
    ("Rihanna - Umbrella (Original Mix)", "Rihanna - Umbrella"),
    ("Umbrella (Original Mix) - Rihanna", "Umbrella - Rihanna"),
    ("10A - Rihanna - Umbrella", "Rihanna - Umbrella"),          # a Camelot key in front
    ("Rihanna - Umbrella (Moby Remix)", "Rihanna - Umbrella (Moby Remix)"),
])
def test_clean(line, cleaned):
    assert youtube.clean(track(line)).label == cleaned


def test_queries_say_less_each_time():
    assert youtube.search_queries(track("Rihanna feat. Jay-Z - Big Umbrella (Moby Remix)")) == [
        "Rihanna feat. Jay-Z - Big Umbrella (Moby Remix)", "Rihanna Big Umbrella", "Big Umbrella"]


def test_one_word_title_is_never_searched_alone():
    assert youtube.search_queries(track("Rihanna - Umbrella")) == ["Rihanna - Umbrella", "Rihanna Umbrella"]


def test_exact_match_stops_at_the_first_query(search):
    assert search("Rihanna - Umbrella", video("Moby - Porcelain"), video("Rihanna - Umbrella")) == "Rihanna - Umbrella"
    assert search.queries == ["ytsearch8:Rihanna - Umbrella"]


def test_id_remix_takes_the_original_not_a_random_remix(search):
    assert search("58:19 - 01:01:45 - Rihanna - Don't Stop The Music (ID Remix)",
                  video("Rihanna - Don't Stop The Music (Moby Remix)"),
                  video("Rihanna - Don't Stop The Music")) == "Rihanna - Don't Stop The Music"


def test_named_remix_is_preferred(search):
    assert search("Rihanna - Umbrella (Moby Remix)", video("Rihanna - Umbrella"),
                  video("Rihanna - Umbrella (Moby Remix)")) == "Rihanna - Umbrella (Moby Remix)"


def test_missing_remix_falls_back_to_the_original(search):
    assert search("Rihanna - Umbrella (Hoffstadt Rework)", video("Rihanna - Umbrella")) == "Rihanna - Umbrella"
    assert len(search.queries) == 2                 # only after every query was tried


def test_title_and_artist_the_wrong_way_round(search):
    assert search("Porcelain - Moby feat. Orbital", video("Moby - Porcelain")) == "Moby - Porcelain"


def test_flipped_reading_needs_the_whole_artist(search):
    assert search("Chaos - Lost In A Rave", video("Lost in Chaos")) is None


@pytest.mark.parametrize("line, title", [
    ("The Alchemis - Golden Hour", "The Alchemist - Golden Hour"),       # cut off
    ("lyakuh - Golden Hour", "Iyakuh - Golden Hour"),                    # one letter off
])
def test_small_typos_in_long_words(search, line, title):
    assert search(line, video(title)) == title


def test_short_words_must_match_exactly(search):
    assert search("Moby - Dawn", video("Moby - Down")) is None


@pytest.mark.parametrize("bad", [
    video("Rihanna - Umbrella → Moby - Porcelain → Orbital - Halcyon"),  # a live medley
    video("Rihanna - Umbrella (Teaser)"),
    video("Rihanna - Umbrella", duration=30),
    video("Rihanna - Umbrella", duration=3600),
])
def test_wrong_kind_of_video_is_rejected(search, bad):
    assert search("Rihanna - Umbrella", bad) is None


def test_soundcloud_rejects_fan_remixes(search):
    assert search("Rihanna - Umbrella", video("Rihanna - Umbrella (Fan Remix)"), site="soundcloud") is None
    assert search.queries[0].startswith("scsearch8:")


@pytest.mark.parametrize("line, searched", [
    ("Rihanna - ID", False),
    ("Rihanna - ID (Moby Remix)", False),
    ("Rihanna - Umbrella", True),
])
def test_unidentified_songs_are_not_searched(monkeypatch, tmp_path, line, searched):
    calls = []
    monkeypatch.setattr(engine, "find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(youtube, "find", lambda t, results, site: calls.append(site))
    got = asyncio.run(engine.Engine({}).fetch(track(line), str(tmp_path)))
    assert got.path is None
    assert calls == (["youtube", "soundcloud"] if searched else [])
    assert ("unidentified" in got.msg) is not searched
