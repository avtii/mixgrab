"""Find the tracklist of a YouTube / SoundCloud / Mixcloud mix, DJ set or playlist.

Sources, in order of trust (Mixcloud first uses the tracklist it shows under the show):
  1. Playlist entries (when the URL is a playlist): a short one is a song, a long one is an album or
     a set with a tracklist of its own (Part), found the same way as for a single link
  2. Video chapters
  3. Video description
  4. Comments (uploader's / pinned first, then the one with the most tracks)
"""
from __future__ import annotations

import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

import yt_dlp


@dataclass
class Track:
    index: int
    artist: str
    title: str
    start: Optional[int] = None      # seconds into the mix
    length: Optional[int] = None     # approximate length in seconds
    # the number in the file name when it differs from index (a download started before the final
    # numbering was known); None means index
    file_no: Optional[int] = field(default=None, compare=False, repr=False)

    @property
    def label(self) -> str:
        return f"{self.artist} - {self.title}"


@dataclass
class Part:
    """A long playlist entry: probably an album or a DJ set. open_part() reads its own tracklist."""
    index: int                       # its place in the playlist (songs and parts share one numbering)
    title: str
    url: str
    duration: Optional[int] = None
    song: Optional[Track] = None     # the entry read as one song, in case it turns out to be just that


@dataclass
class Tracklist:
    source_title: str
    found_in: str
    tracks: list[Track] = field(default_factory=list)
    duration: Optional[int] = None
    unknown: int = 0          # "ID - ID" style placeholder lines in the source
    playlist: bool = False    # the link is a playlist: tracks are its songs, parts its albums and sets
    parts: list[Part] = field(default_factory=list)

    def looks_incomplete(self, max_avg_len: int = 600) -> bool:
        if not self.tracks:
            return True
        if self.unknown:
            return True
        if self.playlist or not self.duration:
            return False
        return self.duration / len(self.tracks) > max_avg_len


# minutes may run past 99 in long mixes ("123:45")
TS_RE = re.compile(r"[\[(]?\b(?:(\d{1,2}):)?(\d{1,3}):(\d{2})\b[\])]?")
RANGE_END_RE = re.compile(r"\s*(?:[-–—~]|to)\s*[\[(]?(?:\d{1,2}:)?\d{1,3}:\d{2}\b[\])]?(?=\s*[-–—~|:]?\s*\S)", re.I)
NUM_RE = re.compile(r"^\s*(?:#|no\.?\s*)?\d{1,3}\s*[.)\]:]\s*|^\s*0\d\s+(?=\S)", re.I)  # bare "01 " only when zero-padded (keeps "50 Cent")
# "A - B", "A – B", and the lopsided "A -B" / "A- B" (never the inside of "Jay-Z")
SEP_RE = re.compile(r"\s+[-–—~|]\s+|\s*[–—]\s*|\s+-(?=[^\s\d-])|(?<=[^\s-])-\s+")
LEAD_JUNK_RE = re.compile(r"^[^\w(\[]+", re.UNICODE)
TRAIL_JUNK_RE = re.compile(r"[\s\-–—|:,.]+$")
VIDEO_JUNK_RE = re.compile(
    r"\s*[\[(](?:official\s*)?(?:music\s*)?(?:video|audio|visuali[sz]er|lyrics?(?:\s*video)?|hd|hq|4k|"
    r"full\s*album|premiere|clip|out\s*now)[^\])]*[\])]",
    re.I,
)
UNKNOWN = {"id", "unknown", "?", "??", "???", "tba", "unreleased"}
ID_LINE_RE = re.compile(r"(?:^|[\s\-–—.)])(?:ID|\?\?+)\s*[-–—]\s*(?:ID|\?\?+)(?:\s|$)")


def count_unknown(text: str) -> int:
    return sum(bool(ID_LINE_RE.search(l)) for l in text.splitlines())


def _ts_to_sec(h, m, s) -> int:
    return int(h or 0) * 3600 + int(m) * 60 + int(s)


def parse_line(line: str) -> Optional[tuple[str, str, Optional[int]]]:
    """Parse one 'NN. Artist - Title 1:23:45'-style line. Returns (artist, title, start)."""
    if not line or "http" in line.lower() or len(line) > 200:
        return None
    start = None
    m = TS_RE.search(line)
    if m:
        start = _ts_to_sec(*m.groups())
        a, b = m.span()
        ts = m.group(0)
        # drop a bracket only together with its partner: "(Live at 1:23)" mustn't become "(Live at"
        if ts[0] in "[(" and ts[-1] not in ")]":
            a += 1
        if ts[-1] in ")]" and ts[0] not in "[(":
            b -= 1
        rest = line[b:]
        # a time range "58:19 - 1:01:45 - Artist - Title": the end time goes too
        end = RANGE_END_RE.match(rest)
        if end:
            rest = rest[end.end():]
            if ts[0] in "[(" and end.group(0)[-1] in ")]":     # "[1:02:03 - 1:05:00]"
                a = m.start()
        line = line[:a] + " " + rest
    line = LEAD_JUNK_RE.sub("", line.strip())
    line = NUM_RE.sub("", line)
    line = LEAD_JUNK_RE.sub("", line)
    line = TRAIL_JUNK_RE.sub("", line).strip()
    parts = [p.strip() for p in SEP_RE.split(line, maxsplit=1)]
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return None
    artist, title = parts
    # "01 - Artist - Title" leftover
    if artist.isdigit():
        sub = [p.strip() for p in SEP_RE.split(title, maxsplit=1)]
        if len(sub) != 2:
            return None
        artist, title = sub
    title = VIDEO_JUNK_RE.sub("", title).strip()
    title = TRAIL_JUNK_RE.sub("", title).strip()
    if not artist or not title or len(artist) > 100:
        return None
    if artist.lower() in UNKNOWN and title.lower() in UNKNOWN:
        return None
    return artist, title, start


# "Open Heart, released February 14, 2023, Some Records"
RELEASED_RE = re.compile(r"\breleased\s+(?:on\s+)?(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d"
                         r"|\d{1,4}\b)", re.I)
_ROLE = (r"(?:(?:lead|backing|back|electric|acoustic|bass|live|modular|upright|double|sound|video|stage)\s+)*"
         r"(?:synth(?:s|esi[sz]ers?)?|(?:bass)?guitars?|bass|(?:hang)?drums?|percussions?|vocals?|voice|keys|keyboards?|piano|organ|flutes?|"
         r"sax(?:ophone)?|trumpet|violin|cello|harp|didgeridoo|handpan|sitar|tabla|clarinet|trombone|electronic(?:s|a)|fuyara|(?:\w+\s+){0,2}singing|"
         r"programming|effects|fx|mix(?:ing|ed)?|master(?:ing|ed)?|record(?:ing|ed)|sound|engineer(?:ing)?|"
         r"produc(?:tion|er|ed)|artwork|visuals?|cameras?|edit(?:ing|or)|lights?|photos?|photography)(?:\s+by)?")
ROLE_RE = re.compile(_ROLE, re.I)
ROLE_SEP_RE = re.compile(r"\s*[,&/+]\s*|\s+and\s+", re.I)


def _is_credit(t: Track) -> bool:
    """'Tibor – synths, vocals' or 'Mastering: Someone - Some Studio': who did what, not a song.
    One known role in the list is enough: there is always an instrument missing from ROLE_RE."""
    return t.start is None and any(ROLE_RE.fullmatch(part) for x in (t.artist, t.title)
                                   for part in ROLE_SEP_RE.split(x.split(":")[0].strip()))


def _drop_numbers(raws: list[str], tracks: list[Track], field_: str) -> None:
    """Bare track numbers ('10 Jinn's Touch') look like part of a name, so parsing one line leaves them.
    When the lines count up one by one, they are numbers: take them off."""
    nums = [re.match(r"(\d{1,3})(?!\w)", LEAD_JUNK_RE.sub("", TS_RE.sub(" ", raw).strip())) for raw in raws]
    if len(nums) < 3 or not all(nums):
        return
    seq = [int(m.group(1)) for m in nums]
    if any(b - a != 1 for a, b in zip(seq, seq[1:])):
        return
    for n, t in zip(seq, tracks):
        m = re.match(r"0*(\d+)\s+(?=\S)", getattr(t, field_))
        if m and int(m.group(1)) == n:
            setattr(t, field_, getattr(t, field_)[m.end():])


def parse_block(text: str) -> list[Track]:
    tracks: list[Track] = []
    raws: list[str] = []
    for raw in text.splitlines():
        p = parse_line(raw)
        if p and not (p[2] is None and RELEASED_RE.search(raw)):
            tracks.append(Track(len(tracks) + 1, *p))
            raws.append(raw)
    credits = [_is_credit(t) for t in tracks]
    if sum(credits) >= 2:                  # one could be a song called "Drums"; several are a line-up
        keep = [i for i, c in enumerate(credits) if not c]
        if sum(tracks[i].start is None for i in keep) <= sum(credits):   # the rest of the line-up
            keep = [i for i in keep if tracks[i].start is not None]
        tracks, raws = [tracks[i] for i in keep], [raws[i] for i in keep]
        for i, t in enumerate(tracks, 1):
            t.index = i
    _drop_numbers(raws, tracks, "artist")
    return tracks


def _fill_lengths(tracks: list[Track], total: Optional[int]) -> None:
    for i, t in enumerate(tracks):
        if t.start is None or t.length is not None:
            continue
        nxt = tracks[i + 1].start if i + 1 < len(tracks) else total
        if nxt is not None and nxt > t.start:
            t.length = nxt - t.start


def _good(tracks: list[Track]) -> bool:
    if len(tracks) >= 3:
        return True
    return len(tracks) >= 2 and all(t.start is not None for t in tracks)


# Extra yt-dlp options applied everywhere (e.g. {"cookiefile": "..."} on servers YouTube distrusts)
# Changed by the web app while downloads run in worker threads: change it only under _EXTRA_LOCK and
# read it through ydl_extra(), so a download never sees half a change (e.g. old cookies dropped, new
# ones not set yet).
YDL_EXTRA: dict = {}
_EXTRA_LOCK = threading.Lock()
if not shutil.which("deno") and shutil.which("node"):
    YDL_EXTRA["js_runtimes"] = {"node": {}}   # YouTube needs a JS runtime; yt-dlp only enables deno by default


def ydl_extra() -> dict:
    """A consistent copy of YDL_EXTRA."""
    with _EXTRA_LOCK:
        return dict(YDL_EXTRA)


def use_pot_provider(base_url: str | None) -> None:
    """Get YouTube proof-of-origin tokens from a bgutil provider server, so servers pass the bot check
    without cookies (needs the bgutil-ytdlp-pot-provider yt-dlp plugin)."""
    with _EXTRA_LOCK:
        if base_url:
            YDL_EXTRA["extractor_args"] = {"youtubepot-bgutilhttp": {"base_url": [base_url]}}
        else:
            YDL_EXTRA.pop("extractor_args", None)


def use_cookies(file: str | None = None, browser: str | None = None) -> None:
    """Send YouTube cookies with every yt-dlp call: a cookies.txt file, or read live from a browser."""
    with _EXTRA_LOCK:
        YDL_EXTRA.pop("cookiefile", None)
        YDL_EXTRA.pop("cookiesfrombrowser", None)
        if file:
            YDL_EXTRA["cookiefile"] = file
        elif browser:
            YDL_EXTRA["cookiesfrombrowser"] = (browser,)


COOKIE_BROWSERS = ("firefox", "edge", "chrome", "brave", "opera", "vivaldi", "chromium", "safari")
_YT_DOMAINS = ("youtube.com", "google.com")
# session cookies only a signed-in account has (SID/LOGIN_INFO can outlive a sign-out)
_SIGNED_IN = {"SAPISID", "__Secure-3PSID", "__Secure-1PSID"}


class _QuietLog:
    def debug(self, m): pass
    def info(self, m): pass
    def warning(self, m, **k): pass
    def error(self, m): pass


def export_youtube_cookies(dest, browser: str | None = None, profile: str | None = None,
                           keyring: str | None = None, require_signed_in: bool = False,
                           keep_signed_in: bool = False) -> dict:
    """Read the YouTube/Google cookies from a browser (or a Firefox profile folder) and save them as cookies.txt.
    Without a browser, tries each installed one and keeps the first that is signed in to YouTube.
    With keep_signed_in, a signed-in cookies file already at dest is never replaced by signed-out cookies.
    Returns {"browser", "cookies", "signed_in", "kept"}; raises RuntimeError with per-browser reasons if none work."""
    from yt_dlp.cookies import YoutubeDLCookieJar, extract_cookies_from_browser
    tried = []
    import sys
    for b in ([browser] if browser else [x for x in COOKIE_BROWSERS if x != "safari" or sys.platform == "darwin"]):
        try:
            jar = extract_cookies_from_browser(b, profile, logger=_QuietLog(), keyring=keyring)
        except Exception as e:
            msg = str(e).lower()
            why = ("locked - close the browser and try again" if "could not copy" in msg
                   else "encrypted (Chrome's app-bound encryption)" if "decrypt" in msg or "app-bound" in msg or "appbound" in msg
                   else "not installed" if "could not find" in msg or "not found" in msg
                   else (str(e).strip() or type(e).__name__).splitlines()[0][:100])
            tried.append(f"{b}: {why}")
            continue
        yt = [c for c in jar if any(c.domain.lstrip(".") == d or c.domain.endswith("." + d) for d in _YT_DOMAINS)]
        signed = any(c.name in _SIGNED_IN for c in yt if "youtube" in c.domain)
        if not yt:
            tried.append(f"{b}: no YouTube cookies")
            continue
        if not signed:
            tried.append(f"{b}: has YouTube cookies but is not signed in to YouTube")
            if not browser or require_signed_in:
                continue
        if not signed and keep_signed_in and cookies_signed_in(dest):
            return {"browser": b, "cookies": len(yt), "signed_in": False, "kept": True}
        out = YoutubeDLCookieJar(str(dest))
        for c in yt:
            out.set_cookie(c)
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(dest, os.O_CREAT | os.O_WRONLY, 0o600))   # owner-only before any cookie is written
        os.chmod(dest, 0o600)                                       # also if the file was already there
        out.save(ignore_discard=True, ignore_expires=True)
        return {"browser": b, "cookies": len(yt), "signed_in": signed, "kept": False}
    raise RuntimeError("\n".join(tried) or "no browser found")


def cookies_signed_in(path) -> bool:
    """True when a cookies.txt holds a YouTube sign-in cookie."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 7 and "youtube" in parts[0] and parts[5] in _SIGNED_IN:
                    return True
    except OSError:
        pass
    return False


def is_bot_check(e: BaseException) -> bool:
    s = str(e)
    return "confirm you" in s and "bot" in s


def no_formats(e: BaseException) -> bool:
    """YouTube offered no audio/video (e.g. the signed-in account is in the SABR-only streaming experiment)."""
    s = str(e)
    return "Requested format is not available" in s or "Only images are available" in s


def run_ydl(opts: dict, fn):
    """Run fn(YoutubeDL) with opts + YDL_EXTRA. If cookies leave YouTube offering only images (SABR-only
    accounts), retry once without them; if that fails too, raise the original error."""
    extra = ydl_extra()
    cookies = bool({"cookiefile", "cookiesfrombrowser"} & extra.keys())
    first = {**opts, **extra}
    if cookies and "logger" not in first:
        first["logger"] = _QuietLog()     # a retry follows; the error still reaches us via the exception
    try:
        with yt_dlp.YoutubeDL(first) as y:
            return fn(y)
    except yt_dlp.utils.DownloadError as e:
        if not no_formats(e) or not cookies:
            raise
        bare = {k: v for k, v in extra.items() if k not in ("cookiefile", "cookiesfrombrowser")}
        try:
            with yt_dlp.YoutubeDL({**opts, **bare}) as y:
                return fn(y)
        except yt_dlp.utils.DownloadError:
            raise e from None


def _ydl(extra: dict) -> yt_dlp.YoutubeDL:
    # metadata only (title, chapters, description, comments): don't fail when YouTube offers no formats
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noprogress": True,
            "ignore_no_formats_error": True}
    base = ydl_extra()
    opts.update(base)
    if "extractor_args" in extra and "extractor_args" in base:   # keep e.g. the PO-token provider setting
        extra = {**extra, "extractor_args": {**base["extractor_args"], **extra["extractor_args"]}}
    opts.update(extra)
    return yt_dlp.YoutubeDL(opts)


class LinkError(RuntimeError):
    """The link can't be used as it is; the message says what to paste instead."""


MIX_ENTRIES = 25      # a YouTube Mix goes on for as long as you ask: how many entries to take by default


def is_youtube_mix(url: str) -> bool:
    """A Mix / radio YouTube makes up on the spot (list=RD...). RDCLAK... are ordinary, edited playlists."""
    u = urlparse(url)
    lst = (parse_qs(u.query).get("list") or [""])[0]
    return bool(re.search(r"(^|\.)(youtube\.com|youtu\.be)$", u.hostname or "", re.I)) \
        and lst.startswith("RD") and not lst.startswith("RDCLAK")


def openable_url(url: str) -> str:
    """YouTube has no page for a bare Mix link (playlist?list=RD<video id>: "This playlist type is
    unviewable"), only for a video playing in that Mix, so name the video the Mix was made from."""
    if not is_youtube_mix(url):
        return url
    u = urlparse(url)
    q = parse_qs(u.query)
    if q.get("v") or (u.hostname or "").lower().endswith("youtu.be"):
        return url
    m = re.fullmatch(r"RD(?:MM|AMVM)?([\w-]{11})", q["list"][0])
    if not m:
        raise LinkError("YouTube can't open this Mix from its link alone. Play a video in the Mix and "
                        "paste that page's address (the one with both v= and list= in it).")
    return f"https://www.youtube.com/watch?v={m.group(1)}&list={q['list'][0]}"


def fetch_tracklist(url: str, log=print, online: bool = True, max_entries: Optional[int] = None) -> Tracklist:
    """max_entries: read only that many entries of a playlist (default: all; MIX_ENTRIES of a YouTube Mix)."""
    mix = is_youtube_mix(url)
    url = openable_url(url)
    limit = max_entries or (MIX_ENTRIES if mix else None)
    with _ydl({"extract_flat": "in_playlist", **({"playlistend": limit} if limit else {})}) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        raise RuntimeError("couldn't read anything from that link")
    unread = _load_titles(info) if info.get("_type") == "playlist" else 0
    tl = None
    if info.get("extractor_key") == "Mixcloud":
        try:
            tl = _from_mixcloud(info)
        except Exception as e:
            log(f"Mixcloud tracklist unavailable ({e}); reading the description instead.")
    tl = tl or _from_youtube(url, info, log)
    if unread:
        tl.found_in += f" ({unread} couldn't be read)"
    if online and info.get("_type") != "playlist" and tl.looks_incomplete():
        from .lookup import lookup
        found = lookup(info, log)
        if found and (len(found.tracks) > len(tl.tracks)
                      or (getattr(found, "verified", False) and len(found.tracks) >= 0.6 * len(tl.tracks))
                      or (len(found.tracks) == len(tl.tracks) and found.unknown < tl.unknown)):
            return found
    if tl.playlist and mix:
        tl.found_in += f" (YouTube Mix, first {limit})"
    return tl


def _load_titles(info: dict) -> int:
    """SoundCloud and Mixcloud playlists list only links: read each entry's own page for its title, uploader
    and length. Updates info["entries"]; returns how many entries couldn't be read (removed, blocked...)."""
    info["entries"] = list(info.get("entries") or [])
    todo = [e for e in info["entries"] if isinstance(e, dict) and e.get("url") and not e.get("title")
            and e.get("ie_key") in ("Soundcloud", "Mixcloud")]
    if not todo:
        return 0
    error = None
    # no SoundCloud formats: looking them up costs several requests a track, and it allows ~600 per 10 minutes
    with _ydl({"logger": _QuietLog(), "socket_timeout": 30,
               "extractor_args": {"soundcloud": {"formats": ["none"]}}}) as ydl:
        for wait in (0, 3):                       # a second go rides out a short network outage
            if not todo:
                break
            time.sleep(wait)
            failed = []
            for e in todo:
                try:
                    got = ydl.extract_info(e["url"], download=False, ie_key=e["ie_key"], process=False) or {}
                except yt_dlp.utils.DownloadError as err:
                    got, error = {}, err
                if not got.get("title"):
                    failed.append(e)
                    continue
                e.update({k: got[k] for k in ("title", "uploader", "webpage_url") if got.get(k)})
                secs = int(got.get("duration") or 0)
                # 30 s is what SoundCloud reports for a subscriber-only track, not the song's length
                if secs and not (e["ie_key"] == "Soundcloud" and secs in (29, 30)):
                    e["duration"] = secs
            todo = failed
    if error and not any(isinstance(e, dict) and e.get("title") for e in info["entries"]):
        raise error
    return len(todo)


_MIXCLOUD_Q = """query($l: CloudcastLookup!) { cloudcastLookup(lookup: $l) { sections { __typename
  ... on TrackSection { artistName songName startSeconds } ... on ChapterSection { chapter startSeconds } } } }"""


def _from_mixcloud(info: dict) -> Optional[Tracklist]:
    """The tracklist Mixcloud shows under a show (its public API returns it empty; the site's GraphQL doesn't)."""
    import json
    import urllib.request
    parts = [p for p in urlparse(info.get("webpage_url") or "").path.split("/") if p]
    if len(parts) < 2:
        return None
    body = json.dumps({"query": _MIXCLOUD_Q,
                       "variables": {"l": {"username": parts[0], "slug": parts[1]}}}).encode()
    req = urllib.request.Request("https://app.mixcloud.com/graphql", body,
                                 {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 mixgrab"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.load(r)
    sections = ((data.get("data") or {}).get("cloudcastLookup") or {}).get("sections") or []
    tracks, unknown = [], 0
    for sec in sections:
        start = sec.get("startSeconds")
        if sec.get("__typename") == "TrackSection":
            artist, title = (sec.get("artistName") or "").strip(), (sec.get("songName") or "").strip()
            if artist.lower() in UNKNOWN and title.lower() in UNKNOWN:
                unknown += 1
            elif artist and title:
                tracks.append(Track(len(tracks) + 1, artist, title, start))
        else:                                   # chapter: "UNKNOWN" placeholder, or free text
            p = parse_line(sec.get("chapter") or "")
            if p:
                tracks.append(Track(len(tracks) + 1, p[0], p[1], start))
            elif (sec.get("chapter") or "").strip().lower() in UNKNOWN:
                unknown += 1
    if not _good(tracks):
        return None
    total = info.get("duration")
    _fill_lengths(tracks, total)
    return Tracklist(info.get("title") or "mix", "Mixcloud tracklist", tracks, total, unknown)


LONG_ENTRY = 20 * 60       # a playlist entry this long is opened as an album or a set
SHORT_ALBUM = 10 * 60      # ...or this long, when its title says it is one
LONG_SONG = 30 * 60        # up to here, an entry with no tracklist and no hint in its title is one long song
ALBUM_RE = re.compile(r"\b(?:full\s+(?:set|mix)|(?:dj|live)[\s-]+(?:set|mix)|mix\s?tape|megamix|EP|LP|"
                      r"album(?!\s+(?:version|edit|mix)))\b", re.I)
SET_RE = re.compile(r"\b(?:mix|set|live|session|sessions|podcast|radio|episode|b2b|boiler\s+room|festival|"
                    r"essential|compilation|hours?|mixed\s+by)\b|@", re.I)


def is_long(e: dict) -> bool:
    """A playlist entry to open for a tracklist of its own, rather than take as one song."""
    secs = e.get("duration") or 0
    if not secs:
        return e.get("ie_key") == "Mixcloud"      # Mixcloud holds shows and sets, not single songs
    return secs >= LONG_ENTRY or (secs >= SHORT_ALBUM and bool(ALBUM_RE.search(e.get("title") or "")))


def _entry_song(n: int, e: dict) -> Optional[Track]:
    """A playlist entry read as one song."""
    p = parse_line(e["title"])
    if p:
        return Track(n, p[0], p[1], None, e.get("duration"))
    if e.get("channel") or e.get("uploader"):
        # "Title" uploaded by "Artist - Topic" (YouTube Music auto channels) or the artist (SoundCloud sets)
        ch = re.sub(r"\s*-\s*Topic$", "", e.get("channel") or e.get("uploader") or "")
        return Track(n, ch, VIDEO_JUNK_RE.sub("", e["title"]).strip(), None, e.get("duration"))
    return None


def open_part(part: Part, log=print) -> Optional[Tracklist]:
    """The tracklist of a long playlist entry, found the way a single link's is. It may be empty: a set
    nobody wrote a tracklist for. None: no tracklist, and the entry looks like one long song."""
    tl = fetch_tracklist(part.url, log)
    secs = tl.duration = tl.duration or part.duration
    if not tl.tracks and part.song and secs and (
            secs < LONG_ENTRY or (secs < LONG_SONG and not SET_RE.search(part.title)
                                  and not ALBUM_RE.search(part.title))):
        return None
    return tl


def _from_youtube(url: str, info: dict, log) -> Tracklist:
    title = info.get("title") or url

    # 1. Playlist: each short entry is a song, each long one an album or a set
    if info.get("_type") == "playlist":
        tracks, parts, links = [], [], set()
        for e in info.get("entries") or []:
            if not isinstance(e, dict) or not e.get("title"):    # deleted/private videos come back as None
                continue
            n = len(tracks) + len(parts) + 1
            song = _entry_song(n, e)
            link = e.get("webpage_url") or e.get("url")
            if link and is_long(e):
                if link not in links:             # the same set twice: once is enough
                    links.add(link)
                    parts.append(Part(n, e["title"], link, int(e.get("duration") or 0) or None, song))
            elif song:
                tracks.append(song)
        return Tracklist(title, "playlist entries", tracks, playlist=True, parts=parts)

    total = info.get("duration")

    # 2. Chapters
    chapters = info.get("chapters") or []
    tracks, raws = [], []
    for ch in chapters:
        p = parse_line(ch.get("title") or "")
        if p:
            raws.append(ch["title"])
            st, en = int(ch.get("start_time") or 0), ch.get("end_time")
            tracks.append(Track(len(tracks) + 1, p[0], p[1], st, int(en - st) if en else None))
    if _good(tracks):
        _drop_numbers(raws, tracks, "artist")
        return Tracklist(title, "chapters", tracks, total,
                         sum(count_unknown(c.get("title") or "") for c in chapters))

    # 3. Description
    tracks = parse_block(info.get("description") or "")
    if _good(tracks):
        _fill_lengths(tracks, total)
        return Tracklist(title, "description", tracks, total, count_unknown(info.get("description") or ""))

    # 3b. Single-artist album: chapters / timestamped lines carry titles only ("2. In Suspense 4:25");
    #     the artist comes from the video title ("Artist - Album [Full Album]") or the channel.
    artist = album_artist(info)
    if artist:
        tracks, raws = [], []
        for ch in chapters:
            name = title_only(ch.get("title") or "")
            if name:
                raws.append(ch["title"])
                st, en = int(ch.get("start_time") or 0), ch.get("end_time")
                tracks.append(Track(len(tracks) + 1, artist, name, st, int(en - st) if en else None))
        if _good(tracks):
            _drop_numbers(raws, tracks, "title")
            return Tracklist(title, f"chapters (album by {artist})", tracks, total)
        tracks, raws = [], []
        for line in (info.get("description") or "").splitlines():
            if TS_RE.search(line) and "http" not in line.lower():
                name = title_only(line)
                if name:
                    raws.append(line)
                    m = TS_RE.search(line)
                    tracks.append(Track(len(tracks) + 1, artist, name, _ts_to_sec(*m.groups())))
        if _good(tracks) and all(t.start is not None for t in tracks):
            _drop_numbers(raws, tracks, "title")
            _fill_lengths(tracks, total)
            return Tracklist(title, f"description (album by {artist})", tracks, total)

    # 4. Comments
    log("No tracklist in chapters/description, reading comments...")
    with _ydl({"getcomments": True,
               "extractor_args": {"youtube": {"max_comments": ["400", "all", "100"],
                                              "comment_sort": ["top"]}}}) as ydl:
        info = ydl.extract_info(url, download=False)
    best, best_key = None, None
    for c in (info or {}).get("comments") or []:
        tr = parse_block(c.get("text") or "")
        if not _good(tr):
            continue
        key = (bool(c.get("author_is_uploader") or c.get("is_pinned")), len(tr), c.get("like_count") or 0)
        if best_key is None or key > best_key:
            best, best_key = (tr, c), key
    if best:
        tr, c = best
        _fill_lengths(tr, total)
        return Tracklist(title, f"comment by {c.get('author')}", tr, total, count_unknown(c.get("text") or ""))

    return Tracklist(title, "nothing found", [], total)


VA_RE = re.compile(r"^(va|v\.a\.|various( artists)?|mix|dj mix|playlist)$", re.I)


def album_artist(info: dict) -> Optional[str]:
    """Artist of a single-artist album upload, from 'Artist - Album [Full Album]' or the channel."""
    if re.search(r"compiled by|various artists|\bv\.?a\.?(?=\s|$)|mixed by|\bmix\b|\bdj set\b", info.get("title") or "", re.I):
        return None
    t = VIDEO_JUNK_RE.sub("", info.get("title") or "")
    t = re.sub(r"^\s*[^\w(]*\s*(?:\w+\s*)?(?:psychill|psybient|chillout|ambient)\s*[-|:]\s*", "", t, flags=re.I) \
        if t.count(" - ") >= 2 else t     # "Genre - Artist - Album" channel style
    parts = [p.strip() for p in SEP_RE.split(t, maxsplit=1)]
    if len(parts) == 2 and parts[0] and not VA_RE.match(parts[0]) and len(parts[0]) <= 60:
        return parts[0]
    ch = info.get("artist") or info.get("creator") or ""
    if not ch and (info.get("channel") or "").endswith(" - Topic"):
        ch = info["channel"][:-8]
    return ch.strip() or None


def title_only(line: str) -> Optional[str]:
    line = TS_RE.sub(" ", line)
    line = LEAD_JUNK_RE.sub("", line.strip())
    line = NUM_RE.sub("", line)
    line = LEAD_JUNK_RE.sub("", line)
    line = TRAIL_JUNK_RE.sub("", line).strip()
    if not line or len(line) > 120 or line.lower() in UNKNOWN:
        return None
    return line


def load_tracklist_file(path: str, title: str) -> Tracklist:
    with open(path, encoding="utf-8") as f:
        tracks = parse_block(f.read())
    _fill_lengths(tracks, None)
    return Tracklist(title, f"file {path}", tracks)
