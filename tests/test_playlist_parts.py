"""A playlist mixing songs, an album and a set, through the console app and the web app's job manager.
YouTube, Shazam and the downloads are faked; everything between them is the real code."""
import asyncio
import contextlib
import importlib
import os
import sys
import zipfile

import pytest

from mixgrab import cli, engine, identify, tracklist, youtube
from mixgrab.tracklist import (LinkError, Part, Track, fetch_tracklist, is_long, is_youtube_mix, open_part,
                               openable_url)

W = "https://www.youtube.com/watch?v="
LIST = "https://www.youtube.com/playlist?list=PL1234567890"


def entry(vid, title, secs, channel="Some Channel"):
    return {"_type": "url", "ie_key": "Youtube", "id": vid, "url": W + vid, "title": title, "duration": secs,
            "channel": channel}


def video(vid, title, secs, **more):
    return {"id": vid, "webpage_url": W + vid, "title": title, "duration": secs, "extractor_key": "Youtube", **more}


ENTRIES = [
    entry("song1", "Artist One - Song One", 200),
    entry("album", "Band - Great Album [Full Album]", 1500),
    entry("set01", "DJ Somebody @ Some Festival", 3600),
    None,                                                      # a deleted video
    entry("song2", "Song Two", 240, "Artist Two - Topic"),
    entry("long1", "Old Band - Side Long Song", 1380),
    entry("set02", "DJ Other - Live Set", 3600),
]
VIDEOS = {
    LIST: {"_type": "playlist", "title": "My list", "entries": ENTRIES},
    W + "album": video("album", "Band - Great Album [Full Album]", 1500,
                       description="0:00 First\n8:00 Second\n16:00 Third"),
    W + "set01": video("set01", "DJ Somebody @ Some Festival", 3600),
    W + "set02": video("set02", "DJ Other - Live Set", 3600),
    W + "long1": video("long1", "Old Band - Side Long Song", 1380),
}
# what plays in each set: song title -> from second
PLAYS = {"set01": [("Alpha", 0), ("Beta", 1200), ("Gamma", 2400)], "set02": [("Delta", 0), ("Epsilon", 1800)]}


class Shazam:
    """Knows PLAYS; a clip is b"<set>:<second>". Refuses for good after `limit` answers."""
    limit = None

    def __init__(self):
        self.asked = []

    async def recognize(self, data):
        if self.limit is not None and len(self.asked) >= self.limit:
            raise RuntimeError("429 too many requests")
        vid, at = data.decode().split(":")
        self.asked.append((vid, int(at)))
        title = [t for t, start in PLAYS[vid] if start <= int(at)][-1]
        return {"track": {"title": title, "subtitle": "Someone"}}


@pytest.fixture
def world(monkeypatch, tmp_path):
    """The outside world, faked. Returns the Shazam double."""
    calls = []

    @contextlib.contextmanager
    def ydl(extra):
        class Y:
            def extract_info(self, url, download=False):
                calls.append((url, extra))
                if url not in VIDEOS:
                    raise RuntimeError("Video unavailable")
                info = dict(VIDEOS[url])
                if "entries" in info:
                    info["entries"] = info["entries"][:extra.get("playlistend")]
                return info
        yield Y()

    def download_audio(url, work, progress=None):
        os.makedirs(work, exist_ok=True)
        path = os.path.join(work, "mixaudio.webm")
        with open(path, "w") as f:
            f.write(url)
        return path

    def clip(ffmpeg, src, at):
        with open(src) as f:
            return f"{f.read().removeprefix(W)}:{at}".encode()

    def download(entry, dest, *a, **k):
        with open(dest + ".mp3", "w") as f:
            f.write("mp3")
        return dest + ".mp3"

    shazam = Shazam()
    shazam.calls = calls
    monkeypatch.setattr(tracklist, "_ydl", ydl)
    monkeypatch.setattr("mixgrab.lookup.lookup", lambda *a: None)
    monkeypatch.setattr(identify, "download_audio", download_audio)
    monkeypatch.setattr(identify, "clip", clip)
    monkeypatch.setattr(identify, "_shazam", lambda: shazam)
    monkeypatch.setattr(identify, "find_ffmpeg", lambda required=True: "ffmpeg")
    monkeypatch.setattr(engine, "find_ffmpeg", lambda required=True: "ffmpeg")
    monkeypatch.setattr(identify, "SHAZAM_GAP", 0)
    monkeypatch.setattr(identify.Pacer, "first_pause", 0)
    monkeypatch.setattr(youtube, "find", lambda t, n, site: {"id": "x", "title": t.label, "channel": "c"})
    monkeypatch.setattr(youtube, "download", download)
    return shazam


def tree(root):
    return sorted(os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/")
                  for d, _, files in os.walk(root) for f in files if ".identify" not in d)


SONGS = ["01 - Artist One - Song One [YT].mp3", "04 - Artist Two - Song Two [YT].mp3",
         "05 - Old Band - Side Long Song [YT].mp3"]
ALBUM = ["Band - Great Album [Full Album]/" + n for n in
         ("01 - Band - First [YT].mp3", "02 - Band - Second [YT].mp3", "03 - Band - Third [YT].mp3")]
SET1 = ["DJ Somebody @ Some Festival/" + n for n in
        ("01 - Someone - Alpha [YT].mp3", "02 - Someone - Beta [YT].mp3", "03 - Someone - Gamma [YT].mp3")]
SET2 = ["DJ Other - Live Set/" + n for n in ("01 - Someone - Delta [YT].mp3", "02 - Someone - Epsilon [YT].mp3")]


# ---------------- reading a playlist ----------------
def test_short_entries_are_songs_and_long_ones_parts(world):
    tl = fetch_tracklist(LIST, lambda *a: None)
    assert [(t.index, t.label) for t in tl.tracks] == [(1, "Artist One - Song One"), (4, "Artist Two - Song Two")]
    assert [(p.index, p.url.removeprefix(W)) for p in tl.parts] == \
        [(2, "album"), (3, "set01"), (5, "long1"), (6, "set02")]


@pytest.mark.parametrize("title, secs, long", [
    ("A - B", 300, False), ("A - B (Extended Mix)", 900, False), ("A - B (Album Version)", 700, False),
    ("A - Some EP", 900, True), ("A - B [Full Album]", 1000, True), ("A - B", 1200, True),
    ("A - Some EP", 300, False), ("A - B", None, False)])
def test_is_long(title, secs, long):
    assert is_long({"title": title, "duration": secs}) is long


def test_mixcloud_show_without_a_length_is_opened():
    assert is_long({"title": "Show 12", "ie_key": "Mixcloud"})


def test_long_entry_without_tracklist(world):
    song = Track(5, "Old Band", "Side Long Song")
    assert open_part(Part(5, "Old Band - Side Long Song", W + "long1", 1380, song), lambda *a: None) is None
    # an hour long, or called a set: something to identify
    assert open_part(Part(6, "DJ Other - Live Set", W + "set02", 3600, song), lambda *a: None).tracks == []


def test_part_folders_never_clash():
    parts = [Part(i, t, "u") for i, t in enumerate(["Live", "live", "A/B", "A_B"], 1)]
    assert list(engine.part_folders(parts).values()) == ["Live", "live (2)", "A_B", "A_B (2)"]


# ---------------- YouTube Mix links ----------------
MIX = "https://youtube.com/playlist?list=RDT10qom6SgX0&playnext=1"


def test_bare_mix_link_opens_through_its_video():
    assert is_youtube_mix(MIX)
    assert openable_url(MIX) == W + "T10qom6SgX0&list=RDT10qom6SgX0"
    assert openable_url("https://youtube.com/playlist?list=RDMMT10qom6SgX0") == W + "T10qom6SgX0&list=RDMMT10qom6SgX0"
    for same in (LIST, W + "abc&list=RDabc", "https://youtu.be/abc?list=RDabc",
                 "https://www.youtube.com/playlist?list=RDCLAK5uy_abcdefghij"):
        assert openable_url(same) == same
    with pytest.raises(LinkError):
        openable_url("https://www.youtube.com/playlist?list=RDEMabcdefghijklmnopqrstuv")


def test_mix_is_limited(world, monkeypatch):
    mix = W + "T10qom6SgX0&list=RDT10qom6SgX0"
    monkeypatch.setitem(VIDEOS, mix, {"_type": "playlist", "title": "Mix", "entries":
                                      [entry(f"v{i}", f"A{i} - B{i}", 200) for i in range(100)]})
    assert len(fetch_tracklist(MIX).tracks) == tracklist.MIX_ENTRIES
    assert len(fetch_tracklist(MIX, max_entries=40).tracks) == 40
    assert len(fetch_tracklist(LIST, max_entries=2).parts) == 1


def test_ytdlp_reads_an_endless_mix_only_to_the_limit(monkeypatch):
    """The example Mix link through yt-dlp's real YouTube playlist code, fed made-up pages."""
    from yt_dlp.extractor.youtube import YoutubeTabIE
    pages = []

    def page(first):
        items = [{"playlistPanelVideoRenderer": {
            "videoId": f"video{i:06d}", "title": {"simpleText": f"Artist {i} - Song {i}"},
            "lengthText": {"simpleText": "1:02:03" if i == 3 else "3:20"},
            "shortBylineText": {"runs": [{"text": "Channel"}]},
            "navigationEndpoint": {"watchEndpoint": {"videoId": f"video{i:06d}", "index": i}}}}
            for i in range(first, first + 25)]
        pages.append(first)
        return {"contents": {"twoColumnWatchNextResults": {"playlist": {"playlist": {
            "title": "Mix - Seed", "playlistId": "RDT10qom6SgX0", "contents": items}}}}}

    def extract_data(self, url, *a, **k):
        assert "v=T10qom6SgX0" in url and "list=RDT10qom6SgX0" in url
        return page(0), {}

    monkeypatch.setattr(YoutubeTabIE, "_extract_data", extract_data)
    monkeypatch.setattr(YoutubeTabIE, "_extract_response", lambda self, **k: page(k["query"]["index"] + 1))
    tl = fetch_tracklist(MIX)
    assert len(tl.tracks) + len(tl.parts) == 25 and len(pages) == 1
    assert [p.title for p in tl.parts] == ["Artist 3 - Song 3"] and tl.parts[0].duration == 3723
    pages.clear()
    tl = fetch_tracklist(MIX, max_entries=60)
    assert len(tl.tracks) + len(tl.parts) == 60 and len(pages) == 3


# ---------------- console app ----------------
@pytest.fixture
def run_cli(world, monkeypatch, tmp_path):
    cfg = {"download_dir": str(tmp_path / "music"), "soulseek": {"username": "u"}, "match": {}, "identify": {}}
    monkeypatch.setattr(cli, "load_config", lambda: {k: dict(v) if isinstance(v, dict) else v for k, v in cfg.items()})
    monkeypatch.setattr(cli, "CONFIG_DIR", tmp_path / "home")
    monkeypatch.setattr(cli, "COOKIES_PATH", tmp_path / "none.txt")

    class NoSoulseek:
        def __init__(self, *a): pass
        async def __aenter__(self): raise RuntimeError("offline")
    monkeypatch.setattr("mixgrab.soulseek.Downloader", NoSoulseek)

    def go(*argv):
        monkeypatch.setattr(sys, "argv", ["mixgrab", *argv])
        with pytest.raises(SystemExit) as e:
            cli.main()
        return e.value.code
    go.root = tmp_path / "music" / "My list"
    return go


def audio(root):
    return [f for f in tree(root) if f.endswith(".mp3")]


def test_console_downloads_songs_album_and_sets(run_cli, world):
    assert run_cli(LIST) == 0
    assert audio(run_cli.root) == sorted(SONGS + ALBUM + SET1 + SET2)
    m3u = [l for l in (run_cli.root / "playlist.m3u").read_text().splitlines() if not l.startswith("#")]
    assert m3u == [SONGS[0], *ALBUM, *SET1, SONGS[1], SONGS[2], *SET2]           # in playlist order
    assert (run_cli.root / "missing.txt").read_text() == ""
    assert (run_cli.root / "DJ Other - Live Set" / "tracklist.txt").exists()
    # again: nothing is identified a second time
    world.asked.clear()
    assert run_cli(LIST) == 0
    assert world.asked == [] and audio(run_cli.root) == sorted(SONGS + ALBUM + SET1 + SET2)


def test_console_rate_limit_stops_the_scan_but_not_the_run_and_resumes(run_cli, world):
    world.limit = 50                       # the first set needs 42 clips, the second dies part-way
    assert run_cli(LIST) == 2
    got = audio(run_cli.root)
    assert set(SONGS + ALBUM + SET1) <= set(got)
    assert "06. DJ Other - Live Set" in (run_cli.root / "missing.txt").read_text()
    first = list(world.asked)
    world.limit = None
    world.asked.clear()
    assert run_cli(LIST) == 0
    assert audio(run_cli.root) == sorted(SONGS + ALBUM + SET1 + SET2)
    assert {v for v, _ in world.asked} == {"set02"} and not set(first) & set(world.asked)


def test_console_only_picks_entries(run_cli, world):
    assert run_cli(LIST, "--only", "2,4") == 0
    assert audio(run_cli.root) == sorted([SONGS[1]] + ALBUM)
    assert W + "set01" not in [u for u, _ in world.calls]


def test_console_no_identify_reports_sets_without_tracklist(run_cli, world):
    assert run_cli(LIST, "--no-identify") == 2
    assert audio(run_cli.root) == sorted(SONGS + ALBUM) and world.asked == []
    assert "no tracklist found" in (run_cli.root / "missing.txt").read_text()


def test_console_dry_run_leaves_the_library_alone(run_cli, world, capsys):
    assert run_cli(LIST, "--dry-run") == 0
    assert not run_cli.root.exists()
    assert "Epsilon" in capsys.readouterr().out


def test_console_unavailable_part_does_not_stop_the_rest(run_cli, world, monkeypatch):
    monkeypatch.delitem(VIDEOS, W + "set01")
    assert run_cli(LIST) == 2
    assert audio(run_cli.root) == sorted(SONGS + ALBUM + SET2)
    assert "Video unavailable" in (run_cli.root / "missing.txt").read_text()


def test_console_playlist_of_songs_keeps_its_flat_folder(run_cli, monkeypatch):
    monkeypatch.setitem(VIDEOS, LIST, {"_type": "playlist", "title": "My list", "entries": [ENTRIES[0], ENTRIES[4]]})
    assert run_cli(LIST) == 0
    assert audio(run_cli.root) == ["01 - Artist One - Song One [YT].mp3", "02 - Artist Two - Song Two [YT].mp3"]
    # the playlist changed order: the songs already here aren't fetched again
    monkeypatch.setitem(VIDEOS, LIST, {"_type": "playlist", "title": "My list", "entries": [ENTRIES[4], ENTRIES[0]]})
    assert run_cli(LIST) == 0
    assert len(audio(run_cli.root)) == 2


def test_console_single_set_still_works(run_cli):
    assert run_cli(W + "set01") == 0
    root = run_cli.root.parent / "DJ Somebody @ Some Festival"
    assert audio(root) == [n.split("/")[1] for n in SET1]
    assert not (root / ".identify").exists()


# ---------------- web app ----------------
@pytest.fixture
def web(world, monkeypatch, tmp_path):
    monkeypatch.setenv("MIXGRAB_DATA", str(tmp_path / "data"))
    from mixgrab.web import jobs, settings
    importlib.reload(settings)
    monkeypatch.setattr(jobs, "S", settings)
    monkeypatch.setattr(jobs, "SHAZAM_GAP", 0)

    async def online(self, job, limit=60):
        job["note"] = ""
    monkeypatch.setattr(jobs.Manager, "_wait_slsk", online)
    return jobs


async def finish(mgr, job, jobs):
    for _ in range(3000):
        await asyncio.sleep(0.01)
        if job["status"] not in jobs.ACTIVE_JOB:
            mgr._flush()
            return
    raise AssertionError(f"still {job['status']}: {job['note']}")


def states(job):
    return {p["index"]: p["status"] for p in job["parts"]}


def test_web_downloads_songs_album_and_sets(web):
    async def go():
        mgr = web.Manager()
        job = mgr.create(LIST, "auto")
        await finish(mgr, job, web)
        assert job["status"] == "done", job["error"]
        assert states(job) == {2: "ready", 3: "ready", 5: "song", 6: "ready"}
        assert tree(mgr.job_dir(job)) == sorted(SONGS + ALBUM + SET1 + SET2)
        assert len({t["index"] for t in job["tracks"]}) == 11
        with zipfile.ZipFile(mgr.build_zip(job)) as z:
            assert sorted(z.namelist()) == sorted(SONGS + ALBUM + SET1 + SET2 + ["tracklist.txt"])
        assert not (web.S.WORK / job["id"] / "3").exists()
        await mgr.add_track(job, "New", "Song")
        await finish(mgr, job, web)
        assert "07 - New - Song [YT].mp3" in tree(mgr.job_dir(job))
    asyncio.run(go())


def test_web_rate_limit_then_resume_after_a_restart(web, world):
    async def go():
        world.limit = 55
        mgr = web.Manager()
        job = mgr.create(LIST, "auto")
        await finish(mgr, job, web)
        assert job["status"] == "done" and states(job)[6] == "limited"
        first = list(world.asked)
        world.limit = None
        world.asked.clear()
        mgr = web.Manager()                                   # a restart keeps the half-done scan
        job = mgr.jobs[job["id"]]
        mgr.resume(job)
        await finish(mgr, job, web)
        assert not web.unfinished_parts(job)
        assert not set(first) & set(world.asked)
        assert tree(mgr.job_dir(job)) == sorted(SONGS + ALBUM + SET1 + SET2)
    asyncio.run(go())


def test_web_new_numbers_after_a_resumed_scan_move_the_files(web):
    async def go():
        mgr = web.Manager()
        job = mgr.create(W + "nothing", "never")
        await finish(mgr, job, web)
        p = {"index": 3, "title": "S", "url": "u", "folder": "S", "status": "limited", "note": "", "found_in": "",
             "listed": []}
        job["parts"] = [p]
        await asyncio.gather(*(mgr._fetch_track(job, t) for t in mgr._place(job, p, [Track(1, "A", "Late", 900)])))
        added = mgr._place(job, p, [Track(1, "A", "Early", 0), Track(2, "A", "Late", 900)])
        assert [t["title"] for t in added] == ["Early"]
        late = next(t for t in job["tracks"] if t["title"] == "Late")
        assert mgr.store.file(late["file"])["path"].endswith("02 - A - Late [YT].mp3")
        assert tree(mgr.job_dir(job)) == ["S/02 - A - Late [YT].mp3"]
    asyncio.run(go())


def test_web_one_scan_at_a_time_across_jobs(web, monkeypatch):
    busy = []
    real = web.identify_into

    async def watched(*a, **k):
        busy.append(1)
        assert len(busy) == 1
        try:
            return await real(*a, **k)
        finally:
            busy.pop()
    monkeypatch.setattr(web, "identify_into", watched)

    async def go():
        mgr = web.Manager()
        both = [mgr.create(LIST, "auto"), mgr.create(W + "set01", "auto")]
        for job in both:
            await finish(mgr, job, web)
            assert job["status"] == "done", job["error"]
    asyncio.run(go())
