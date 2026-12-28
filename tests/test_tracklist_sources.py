"""Whole tracklists: text blocks, files, and picking the right part of a video page.

Video pages are hand-written dicts in yt-dlp's format, so nothing is fetched."""
import pytest

from mixgrab import tracklist
from mixgrab.tracklist import Track, Tracklist, album_artist, fetch_tracklist, load_tracklist_file, parse_block

COMMENT = """Tracklist, thanks for listening!
0:00 - 58:19 - Funk Tribu - Phonky Tribu
58:19 - 01:01:45 - Rihanna - Don't Stop The Music (ID Remix)
01:01:45 - 01:05:00 - ID - ID
01:05:00 - 01:10:00 - Marlon Hoffstadt - It's That Time
"""


@pytest.fixture
def page(monkeypatch):
    """page(info) makes yt-dlp 'return' info for any link. Asking for comments adds info['comments']."""
    def install(info):
        class FakeYDL:
            def __init__(self, extra):
                self.comments = extra.get("getcomments")

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def extract_info(self, url, download):
                assert download is False
                return info if self.comments else {k: v for k, v in info.items() if k != "comments"}

        monkeypatch.setattr(tracklist, "_ydl", FakeYDL)
    return install


def read(**kw):
    return fetch_tracklist("https://youtu.be/x", log=lambda m: None, online=False, **kw)


def labels(tl):
    return [t.label for t in tl.tracks]


def test_block_skips_other_lines_and_numbers_the_rest():
    assert parse_block(COMMENT) == [
        Track(1, "Funk Tribu", "Phonky Tribu", 0),
        Track(2, "Rihanna", "Don't Stop The Music (ID Remix)", 3499),
        Track(3, "Marlon Hoffstadt", "It's That Time", 3900),
    ]


def test_file(tmp_path):
    f = tmp_path / "set.txt"
    f.write_text("0:00 Björk - Jóga\n4:00 Moby - Porcelain\n", encoding="utf-8")
    tl = load_tracklist_file(str(f), "My set")
    assert tl.source_title == "My set"
    assert tl.tracks == [Track(1, "Björk", "Jóga", 0, 240), Track(2, "Moby", "Porcelain", 240, None)]


def test_chapters_come_before_the_description(page):
    page({"title": "Set", "duration": 600, "description": "0:00 X - Y\n5:00 Z - W",
          "chapters": [{"title": "Rihanna - Umbrella", "start_time": 0, "end_time": 200},
                       {"title": "ID - ID", "start_time": 200, "end_time": 300},
                       {"title": "Moby - Porcelain", "start_time": 300, "end_time": 600}]})
    tl = read()
    assert tl.found_in == "chapters"
    assert tl.tracks == [Track(1, "Rihanna", "Umbrella", 0, 200), Track(2, "Moby", "Porcelain", 300, 300)]
    assert tl.unknown == 1


def test_description_lengths_run_to_the_next_track_and_the_end(page):
    page({"title": "Set", "duration": 600, "description": "Hi!\n0:00 Rihanna - Umbrella\n4:00 Moby - Porcelain"})
    tl = read()
    assert tl.found_in == "description"
    assert [t.length for t in tl.tracks] == [240, 360]


def test_comment_with_time_ranges(page):
    page({"title": "Marlon Hoffstadt b2b Funk Tribu", "duration": 4200, "description": "Recorded live.",
          "comments": [{"text": "best set ever", "author": "@a", "like_count": 900},
                       {"text": COMMENT, "author": "@b", "like_count": 3}]})
    tl = read()
    assert tl.found_in == "comment by @b"
    assert labels(tl) == ["Funk Tribu - Phonky Tribu", "Rihanna - Don't Stop The Music (ID Remix)",
                          "Marlon Hoffstadt - It's That Time"]
    assert tl.unknown == 1


def test_uploaders_comment_beats_a_longer_one(page):
    page({"title": "Live at the beach", "duration": 600, "comments": [
        {"text": "0:00 A1 - B1\n1:00 A2 - B2\n2:00 A3 - B3", "author": "@fan", "like_count": 50},
        {"text": "0:00 Rihanna - Umbrella\n4:00 Moby - Porcelain", "author": "@dj", "author_is_uploader": True}]})
    assert read().found_in == "comment by @dj"


def test_single_artist_album(page):
    page({"title": "Solar Fields - Movements [Full Album]", "duration": 600,
          "description": "1. Sol 0:00\n2. Discovering 5:00"})
    tl = read()
    assert labels(tl) == ["Solar Fields - Sol", "Solar Fields - Discovering"]
    assert [t.start for t in tl.tracks] == [0, 300]


def test_playlist(page):
    page({"_type": "playlist", "title": "Faves", "entries": [
        {"title": "Rihanna - Umbrella (Official Video)", "duration": 250},
        None,                                       # a deleted or private video
        {"title": "Porcelain", "channel": "Moby - Topic", "duration": 240}]})
    tl = read()
    assert tl.tracks == [Track(1, "Rihanna", "Umbrella", None, 250), Track(2, "Moby", "Porcelain", None, 240)]
    assert not tl.looks_incomplete()


def test_nothing_found(page):
    page({"title": "Set", "duration": 600, "description": "Enjoy!", "comments": [{"text": "wow"}]})
    tl = read()
    assert (tl.found_in, tl.tracks) == ("nothing found", [])


@pytest.mark.parametrize("info, artist", [
    ({"title": "Solar Fields - Movements [Full Album]"}, "Solar Fields"),
    ({"title": "Movements", "channel": "Solar Fields - Topic"}, "Solar Fields"),
    ({"title": "Various Artists - Goa Classics"}, None),
    ({"title": "Someone - Summer Mix"}, None),
])
def test_album_artist(info, artist):
    assert album_artist(info) == artist


@pytest.mark.parametrize("count, duration, unknown, incomplete", [
    (0, 3600, 0, True),
    (12, 3600, 0, False),
    (3, 3600, 0, True),          # 20 minutes per track: some are missing
    (12, 3600, 1, True),
    (3, None, 0, False),
])
def test_looks_incomplete(count, duration, unknown, incomplete):
    tracks = [Track(i + 1, "A", "B") for i in range(count)]
    assert Tracklist("Set", "description", tracks, duration, unknown).looks_incomplete() is incomplete
