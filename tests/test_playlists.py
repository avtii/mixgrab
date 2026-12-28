"""SoundCloud sets and Mixcloud playlists, through yt-dlp's real extractors with canned API answers.
Run: python -m unittest discover tests"""
import unittest
from unittest import mock

from yt_dlp.extractor.mixcloud import MixcloudBaseIE
from yt_dlp.extractor.soundcloud import SoundcloudBaseIE
from yt_dlp.utils import ExtractorError

from mixgrab import tracklist

SET_URL = "https://soundcloud.com/label/sets/songs"
MC_URL = "https://www.mixcloud.com/dj/playlists/songs/"
SC_TRACKS = {
    "1": {"title": "Artist One - Song One", "duration": 215400},
    "2": {"title": "Song Two", "duration": 180000},
    "3": {"title": "Artist Three - Song Three", "duration": 30000},     # subscriber-only: a 30 s preview
}
MC_SHOWS = {"one": ("Artist One - Song One", 200), "two": ("Song Two", 300)}


class Playlists(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.fail = {}              # id -> how many more times reading it fails
        for p in (mock.patch.object(SoundcloudBaseIE, "_initialize_pre_login",
                                    lambda ie: setattr(ie, "_CLIENT_ID", "x")),
                  mock.patch.object(SoundcloudBaseIE, "_call_api", lambda ie, url, *a, **k: self.soundcloud(url)),
                  mock.patch.object(MixcloudBaseIE, "_call_api", lambda ie, *a, **k: self.mixcloud(*a, **k)),
                  mock.patch.object(tracklist.time, "sleep")):
            p.start()
            self.addCleanup(p.stop)

    def read(self, key):
        self.calls.append(key)
        if self.fail.get(key, 0) > 0:
            self.fail[key] -= 1
            raise ExtractorError("Unable to download JSON metadata", expected=True)

    def soundcloud(self, url):
        if "/sets/" in url:         # the first tracks come with a link, the rest with only an id
            return {"id": 9, "title": "Songs", "tracks": [
                {"id": 1, "permalink_url": "https://soundcloud.com/label/song-one"}, {"id": 2}, {"id": 3}]}
        key = "1" if url.endswith("song-one") else url.rsplit("/", 1)[-1]
        self.read(key)
        return {"id": int(key), "user": {"username": "Label"}, **SC_TRACKS[key],
                "media": {"transcodings": [{"url": f"https://api-v2.soundcloud.com/media/{key}", "preset": "mp3_1_0",
                                            "format": {"protocol": "progressive", "mime_type": "audio/mpeg"}}]}}

    def mixcloud(self, kind, fields, display_id, username, slug=None):
        if kind == "playlist":
            return {"name": "Songs", "description": "", "items": {
                "edges": [{"node": {"cloudcast": {"slug": s, "url": f"https://www.mixcloud.com/dj/{s}/",
                                                  "owner": {"username": "dj"}}}} for s in MC_SHOWS],
                "pageInfo": {"hasNextPage": False, "endCursor": ""}}}
        self.read(slug)
        return {"name": MC_SHOWS[slug][0], "audioLength": MC_SHOWS[slug][1], "streamInfo": {},
                "owner": {"displayName": "DJ", "username": "dj"}}

    def tracks(self, tl):
        return [(t.index, t.artist, t.title, t.length) for t in tl.tracks]

    def test_soundcloud_set(self):
        tl = tracklist.fetch_tracklist(SET_URL)
        self.assertEqual(self.tracks(tl), [(1, "Artist One", "Song One", 215), (2, "Label", "Song Two", 180),
                                           (3, "Artist Three", "Song Three", None)])
        self.assertEqual((tl.source_title, tl.found_in), ("Songs", "playlist entries"))
        self.assertEqual(self.calls, ["1", "2", "3"])       # one request a track, none for the audio links

    def test_mixcloud_playlist(self):
        tl = tracklist.fetch_tracklist(MC_URL)
        self.assertEqual(self.tracks(tl), [(1, "Artist One", "Song One", 200), (2, "DJ", "Song Two", 300)])

    def test_short_outage_is_retried_in_order(self):
        self.fail = {"1": 1}
        tl = tracklist.fetch_tracklist(SET_URL)
        self.assertEqual([t.title for t in tl.tracks], ["Song One", "Song Two", "Song Three"])
        self.assertEqual(tl.found_in, "playlist entries")

    def test_unreadable_entry_is_skipped_and_reported(self):
        self.fail = {"2": 99}
        tl = tracklist.fetch_tracklist(SET_URL)
        self.assertEqual([t.title for t in tl.tracks], ["Song One", "Song Three"])
        self.assertEqual(tl.found_in, "playlist entries (1 couldn't be read)")

    def test_nothing_readable_raises(self):
        self.fail = {"one": 99, "two": 99}
        with self.assertRaisesRegex(Exception, "Unable to download"):
            tracklist.fetch_tracklist(MC_URL)


if __name__ == "__main__":
    unittest.main()
