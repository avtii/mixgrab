"""Fallback sources for tracks Soulseek lacks: find a single track on YouTube or SoundCloud and save its
audio as MP3. The file name gets the site's tag: ' [YT]' or ' [SC]'."""
from __future__ import annotations

import glob
import logging
import os
import re
from dataclasses import dataclass
from typing import Optional

import yt_dlp

from .soulseek import VERSION_WORDS, norm, strip_parens, tokens
from .tracklist import Track, run_ydl, ydl_extra

log = logging.getLogger("mixgrab")
LONG_WORDS = {"mix", "set", "dj", "podcast", "album", "compilation", "hour", "hours", "megamix", "full",
              "boiler", "festival", "radio", "show", "episode", "ep"}
SHORT_RE = re.compile(r"\b(clip|snippet|teaser|preview|trailer|sample)\b", re.I)
MASHUP_RE = re.compile(r"\s(x|vs\.?|mashup)\s|\bmash-?up\b", re.I)


class _YdlLog:
    """yt-dlp prints ERROR lines to the console even with quiet=True, over the progress display.
    Its errors also come back as exceptions, which become the track's status, so here they only go to -v."""
    def debug(self, m): pass
    def info(self, m): pass
    def warning(self, m, **k): log.debug("yt-dlp: %s", m)
    def error(self, m): log.debug("yt-dlp: %s", m)


@dataclass(frozen=True)
class Site:
    key: str        # config section and Fetched.source
    name: str       # shown to people
    short: str      # file tag / badge
    search: str     # yt-dlp search prefix

    @property
    def tag(self) -> str:
        return f" [{self.short}]"


SITES = {s.key: s for s in (Site("youtube", "YouTube", "YT", "ytsearch"),
                            Site("soundcloud", "SoundCloud", "SC", "scsearch"))}
TAGS = tuple(s.tag for s in SITES.values())


# "(ID Remix)", "(ID)", "(??? Edit)": a version nobody knows, so the plain song is the best bet
ID_VERSION_RE = re.compile(r"\s*[\[(]\s*(?:id|unknown|\?+)(?:\s+(?:remix|edit|rework|bootleg|flip|vip|mix))?\s*[\])]",
                           re.I)
PLAIN_MIX_RE = re.compile(r"\s*[\[(]\s*original(?:\s+mix)?\s*[\])]", re.I)
KEY_RE = re.compile(r"^\s*\d{1,2}[ab]\s*[-–—]\s*", re.I)     # a DJ's Camelot key in front: "10A - "
FEAT_RE = re.compile(r"\s+(?:feat\.?|ft\.?|featuring|vs\.?|x|with)\s+|\s*[&,/]\s*|\s+and\s+", re.I)


def clean(t: Track) -> Track:
    """The track as worth searching for: no unknown-version or 'Original Mix' tags, no key prefix."""
    artist, title = t.artist, t.title
    if re.fullmatch(r"\d{1,2}[ab]", artist.strip(), re.I):     # "10A - Song - Artist" parsed as artist "10A"
        parts = re.split(r"\s+[-–—]\s+", title, maxsplit=1)
        if len(parts) == 2:
            artist, title = parts
    # both halves: a "Title (Original Mix) - Artist" line has the tag on the left
    title = PLAIN_MIX_RE.sub("", ID_VERSION_RE.sub("", KEY_RE.sub("", title))).strip() or title
    artist = PLAIN_MIX_RE.sub("", ID_VERSION_RE.sub("", KEY_RE.sub("", artist))).strip() or artist
    return Track(t.index, artist, title, t.start)


def main_artist(artist: str) -> str:
    return FEAT_RE.split(artist, maxsplit=1)[0].strip() or artist


def _has(w: str, have: set[str]) -> bool:
    """w is among the words, allowing a cut-off or one-letter-off spelling of a long word ('alchemis')."""
    if w in have:
        return True
    return len(w) >= 5 and any(len(h) >= 5 and (h.startswith(w) or w.startswith(h) or _one_off(w, h)) for h in have)


def _one_off(a: str, b: str) -> bool:
    """Same length, one letter different: 'lyakuh' / 'iyakuh'."""
    return len(a) == len(b) and sum(x != y for x, y in zip(a, b)) == 1


def _score(e: dict, t: Track, site: Site = SITES["youtube"], loose: bool = False,
           whole_artist: bool = False) -> Optional[float]:
    """How well search result e fits track t (None: not it). loose accepts the plain song when the
    tracklist names a remix or rework the site doesn't have; whole_artist wants every word of the
    lead artist (for the 'Title - Artist' reading, where the 'artist' is really a song title)."""
    title = e.get("title") or ""
    if re.search(r"→|->|\s>\s", title):
        return None                                    # "Song A → Song B → Song C": a live medley
    channel = re.sub(r"\s*-\s*Topic$", "", e.get("channel") or e.get("uploader") or "")
    have = set(norm(f"{title} {channel}").split())
    title_words = set(norm(title).split())
    want_title = tokens(t.title) or norm(t.title).split()
    want_artist = tokens(t.artist) or norm(t.artist).split()
    lead = tokens(main_artist(t.artist)) or want_artist
    core = [w for w in tokens(strip_parens(t.title)) if len(w) > 1] or want_title
    if not want_title or not all(_has(w, have) for w in core):
        return None
    pool = core if loose else want_title
    tf = sum(_has(w, have) for w in pool) / len(pool)
    # featured artists are often left out of a video title: the lead artist alone is enough
    af = max(sum(_has(w, have) for w in want_artist) / len(want_artist),
             sum(_has(w, have) for w in lead) / len(lead)) if want_artist else 1
    if tf < 0.75 or af < 0.5 or (whole_artist and not all(_has(w, have) for w in lead)):
        return None
    s = 10 * tf + 5 * af
    wanted = set(norm(t.title).split())
    s -= 4 * len((title_words & VERSION_WORDS) - wanted)
    dur = e.get("duration")
    dur = dur if isinstance(dur, (int, float)) else 0   # flat search results sometimes leave it out or odd
    if dur and (dur < 60 or dur > 20 * 60):
        return None                                    # a snippet (or SoundCloud 30 s preview), or a whole mix
    if (title_words & LONG_WORDS) - wanted and dur > 12 * 60:
        return None
    if (e.get("channel") or "").endswith(" - Topic"):
        s += 4                                         # YouTube Music "Art Track": clean studio audio
    if SHORT_RE.search(title) and not SHORT_RE.search(t.title):
        return None                                    # a clip / snippet / teaser, not the full track
    if site.key == "soundcloud":
        if want_artist and set(want_artist) <= set(norm(channel).split()):
            s += 3                                     # uploaded by the artist's own account
        plain = set(norm(re.sub(r"original\s+mix", "", title, flags=re.I)).split())
        if (plain & (VERSION_WORDS | {"flip", "vip", "mashup"})) - wanted:
            return None                                # SoundCloud is full of fan edits/remixes: exact only
        song = re.split(r"\s+[-–—]\s+", title, maxsplit=1)[-1]     # "A x B - Song" is a collab credit
        if MASHUP_RE.search(song) and not MASHUP_RE.search(t.title):
            return None                                # "A x B" / "A vs B" mashup
    if re.search(r"official\s+audio", title, re.I):
        s += 2
    if re.search(r"\blive\b|\bcover\b|\breact", title, re.I) and not re.search(r"\blive\b", t.title, re.I):
        s -= 5
    return s


def search_queries(t: Track) -> list[str]:
    """What to type into the site's search box, best first. Tracklists are noisy (featured-artist
    lists, remix credits, 'Title - Artist' the wrong way round), so later queries say less."""
    c = clean(t)
    lead, core = main_artist(c.artist), strip_parens(c.title)
    out: list[str] = []
    for q in (f"{c.artist} - {c.title}", f"{lead} {core}", core):
        q = q.strip()
        if q and q.lower() not in (x.lower() for x in out) and (q != core or len(tokens(core)) >= 2):
            out.append(q)
    return out


def find(t: Track, results: int = 8, site: str = "youtube") -> Optional[dict]:
    st = SITES[site]
    c = clean(t)
    forms = (c, Track(c.index, c.title, c.artist, c.start))   # the tracklist may say "Title - Artist"
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": True,
            "logger": _YdlLog(), "socket_timeout": 30}
    opts.update(ydl_extra())
    seen: dict[str, dict] = {}
    with yt_dlp.YoutubeDL(opts) as y:
        for q in search_queries(t):
            info = y.extract_info(f"{st.search}{results}:{q}", download=False)
            for e in (info or {}).get("entries") or []:
                if isinstance(e, dict) and (e.get("url") or e.get("id")):     # skip dead or malformed results
                    seen.setdefault(e.get("id") or e.get("url"), e)
            best = _best(list(seen.values()), forms, st, False, q)
            if best:
                return best
    # nothing exact: the plain song, when the tracklist asks for a remix or rework the site doesn't have
    return _best(list(seen.values()), forms, st, True, "(plain song)")


def _best(entries: list[dict], forms: tuple[Track, ...], st: Site, loose: bool, q: str) -> Optional[dict]:
    best, best_s = None, None
    for e in entries:
        straight = _score(e, forms[0], st, loose)
        flipped = _score(e, forms[1], st, loose, whole_artist=True)
        s = straight if flipped is None else (flipped - 1 if straight is None else max(straight, flipped - 1))
        log.debug("[%02d] %s %s | %r (%s, %ss) -> %s", forms[0].index, st.short, q, e.get("title"),
                  e.get("channel") or e.get("uploader"), e.get("duration"), s)
        if s is not None and (best_s is None or s > best_s):
            best, best_s = e, s
    return best


def _no_previews(ctx):
    """yt-dlp format selector: never settle for a SoundCloud 30-second preview."""
    fmts = [f for f in ctx.get("formats") or [] if "preview" not in (f.get("format_id") or "")
            and f.get("acodec") != "none" and f.get("ext") != "mhtml"]
    if not fmts:
        return
    # known audio-only formats first (acodec None means unknown, which may be a video), then bitrate
    yield max(fmts, key=lambda f: (f.get("acodec") is not None, f.get("vcodec") in (None, "none"),
                                   f.get("abr") or f.get("tbr") or 0, f.get("quality") or 0))


def download(entry: dict, dest_noext: str, ffmpeg: str, quality: str = "0",
             progress=lambda done, total: None, site: str = "youtube") -> str:
    """Download the best audio and convert it to MP3 at dest_noext + '.mp3'. Returns that path."""
    url = entry.get("url") or f"https://www.youtube.com/watch?v={entry['id']}"
    tmpl = dest_noext + ".yt.%(ext)s"
    opts = {"quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True, "logger": _YdlLog(),
            "format": _no_previews if site == "soundcloud" else "bestaudio/best",
            "outtmpl": tmpl, "ffmpeg_location": os.path.dirname(ffmpeg),
            "retries": 10, "fragment_retries": 10, "socket_timeout": 30, "continuedl": True,
            "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                                "preferredquality": quality},
                               {"key": "FFmpegMetadata"}],
            "progress_hooks": [lambda d: progress(d.get("downloaded_bytes") or 0,
                                                  d.get("total_bytes") or d.get("total_bytes_estimate") or 0)]}
    try:
        run_ydl(opts, lambda y: y.download([url]))
        out = dest_noext + ".yt.mp3"
        if not os.path.exists(out) or os.path.getsize(out) == 0:
            raise RuntimeError(f"{SITES[site].name} download produced no MP3")
        final = dest_noext + ".mp3"
        os.replace(out, final)
        return final
    finally:
        remove_partials(dest_noext)


def remove_partials(dest_noext: str):
    """Delete the '.yt.*' working files of a download (finished or not)."""
    for leftover in glob.glob(glob.escape(dest_noext) + ".yt.*"):
        try:
            os.remove(leftover)
        except OSError:
            pass
