"""One tracklist line at a time: parse_line() and its helpers."""
import pytest

from mixgrab.tracklist import count_unknown, parse_line, title_only


@pytest.mark.parametrize("line, expected", [
    ("Daft Punk - Around the World", ("Daft Punk", "Around the World", None)),
    ("Daft Punk – Around the World", ("Daft Punk", "Around the World", None)),
    ("Daft Punk | Around the World", ("Daft Punk", "Around the World", None)),
    ("Daft Punk -Around the World", ("Daft Punk", "Around the World", None)),
    ("Daft Punk- Around the World", ("Daft Punk", "Around the World", None)),
    # only the first separator splits
    ("Orbital - Halcyon - Live", ("Orbital", "Halcyon - Live", None)),
    # a hyphen inside a name isn't a separator
    ("Jay-Z - 99 Problems", ("Jay-Z", "99 Problems", None)),
    ("Blink-182 - Dammit", ("Blink-182", "Dammit", None)),
])
def test_separators(line, expected):
    assert parse_line(line) == expected


@pytest.mark.parametrize("line, start", [
    ("3:20 Rihanna - Umbrella", 200),
    ("[3:20] Rihanna - Umbrella", 200),
    ("(3:20) Rihanna - Umbrella", 200),
    ("1:02:03 Rihanna - Umbrella", 3723),
    ("123:45 Rihanna - Umbrella", 7425),            # minutes past 99
    ("0:00 Rihanna - Umbrella", 0),                 # 0, not None
    ("3:20 - Rihanna - Umbrella", 200),
    ("3:20 | Rihanna | Umbrella", 200),
    ("▶ 3:20 Rihanna - Umbrella", 200),
    ("Rihanna - Umbrella 3:20", 200),
    ("Rihanna - Umbrella [3:20]", 200),
    ("04. Rihanna - Umbrella 1:02:03", 3723),
])
def test_start_time(line, start):
    assert parse_line(line) == ("Rihanna", "Umbrella", start)


@pytest.mark.parametrize("line", [
    "1. Rihanna - Umbrella",
    "1) Rihanna - Umbrella",
    "01 Rihanna - Umbrella",
    "01 - Rihanna - Umbrella",
    "#1. Rihanna - Umbrella",
])
def test_track_number_is_dropped(line):
    assert parse_line(line) == ("Rihanna", "Umbrella", None)


@pytest.mark.parametrize("line, start", [("50 Cent - In Da Club", None), ("12:30 50 Cent - In Da Club", 750)])
def test_number_in_artist_name_is_kept(line, start):
    assert parse_line(line) == ("50 Cent", "In Da Club", start)


# --- time ranges: the end time used to stay in the artist name (pull request 11) ---

def test_range_with_hours_in_the_end_time():
    line = "58:19 - 01:01:45 - Rihanna - Don't Stop The Music (ID Remix)"
    assert parse_line(line) == ("Rihanna", "Don't Stop The Music (ID Remix)", 3499)


@pytest.mark.parametrize("line, start", [
    ("3:20 - 7:45 - Rihanna - Umbrella", 200),
    ("3:20 - 7:45 Rihanna - Umbrella", 200),
    ("3:20-7:45 Rihanna - Umbrella", 200),
    ("3:20 – 7:45 – Rihanna – Umbrella", 200),
    ("3:20 ~ 7:45 | Rihanna - Umbrella", 200),
    ("3:20 to 7:45 Rihanna - Umbrella", 200),
    ("1:02:03 - 1:05:00 - Rihanna - Umbrella", 3723),
    ("[1:02:03 - 1:05:00] Rihanna - Umbrella", 3723),
    ("(1:02:03 - 1:05:00) Rihanna - Umbrella", 3723),
    ("[1:02:03] - [1:05:00] Rihanna - Umbrella", 3723),
    ("07. 1:02:03 - 1:05:00 - Rihanna - Umbrella", 3723),
])
def test_range_forms(line, start):
    assert parse_line(line) == ("Rihanna", "Umbrella", start)


def test_time_inside_a_title_keeps_its_brackets_paired():
    artist, title, start = parse_line("Rihanna - Umbrella (Live at 1:23)")
    assert (artist, start) == ("Rihanna", 83)
    assert title.startswith("Umbrella (Live at") and title.endswith(")")


# --- what is cut from titles, and what isn't a track at all ---

@pytest.mark.parametrize("tag", ["(Official Video)", "[Official Music Video]", "(Official Audio)", "(Lyrics)", "[HD]"])
def test_video_tags_are_dropped(tag):
    assert parse_line(f"Rihanna - Umbrella {tag}") == ("Rihanna", "Umbrella", None)


def test_remix_tag_is_kept():
    assert parse_line("Rihanna - Umbrella (Extended Remix)")[1] == "Umbrella (Extended Remix)"


@pytest.mark.parametrize("line", [
    "",
    "What a set!",
    "- Umbrella",
    "Rihanna -",
    "Follow me - https://example.com/me",
    "Rihanna - " + "x" * 200,                       # a paragraph, not a track
    "ID - ID",
    "3:20 ID - ID",
    "3:20 - 7:45 - ID - ID",
    "?? - ??",
])
def test_not_a_track(line):
    assert parse_line(line) is None


def test_known_artist_with_unknown_song_is_kept():
    assert parse_line("3:20 Rihanna - ID") == ("Rihanna", "ID", 200)


def test_count_unknown():
    assert count_unknown("0:00 ID - ID\n3:20 Rihanna - Umbrella\n7:45 ID – ID\n9:00 ??? - ???\nRihanna - ID") == 3


@pytest.mark.parametrize("line, title", [
    ("2. In Suspense 4:25", "In Suspense"),
    ("4:25 In Suspense", "In Suspense"),
    ("4:25 ID", None),
    ("4:25", None),
])
def test_title_only(line, title):
    assert title_only(line) == title
