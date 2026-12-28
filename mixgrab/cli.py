"""mixgrab: YouTube / SoundCloud / Mixcloud mix URL -> tracklist -> Soulseek downloads."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import secrets
import shutil
import sys
import tomllib
from pathlib import Path

from . import __version__
from .tracklist import (MIX_ENTRIES, LinkError, Tracklist, fetch_tracklist, is_bot_check, is_youtube_mix,
                        load_tracklist_file, open_part, use_cookies)
from .youtube import SITES

CONFIG_DIR = Path(os.environ.get("MIXGRAB_HOME", Path.home() / ".mixgrab"))
CONFIG_PATH = CONFIG_DIR / "config.toml"
COOKIES_PATH = CONFIG_DIR / "youtube-cookies.txt"

BOT_HELP = f"""[red]YouTube asked mixgrab to sign in ("confirm you're not a bot").[/]
Give it your YouTube cookies, once:
  [bold]mixgrab --export-cookies[/]   finds them in your browsers (Firefox works best) and saves them
  [bold]mixgrab --cookies cookies.txt URL[/]   cookies.txt exported from a browser signed in to youtube.com
                                       (saved to {COOKIES_PATH}, used automatically from then on)
  [bold]mixgrab --cookies-from-browser firefox URL[/]   read them live from Firefox/Safari/Edge/Chrome"""

DEFAULT_CONFIG = """\
# mixgrab configuration
download_dir = "{download_dir}"

[soulseek]
# A dedicated account, separate from your SoulseekQt login, so both can be online at once.
# Soulseek creates the account on first login. Change these if you want your own name.
username = "{username}"
password = "{password}"
listen_port = 61234
share_downloads = true      # share the download folder back (many peers refuse non-sharers)

[match]
prefer_lossless = true
min_bitrate = 192           # reject mp3s below this
max_lossless_mb = 250
search_seconds = 12         # how long to collect results per query
parallel_searches = 2
parallel_downloads = 4
max_attempts = 6            # different peers to try per track
queue_timeout = 120         # give up on a peer whose queue doesn't move (s)
stall_timeout = 60          # give up on a transfer with no progress (s)

[identify]
auto = true                 # identify from audio when the tracklist is missing or incomplete
step = 90                   # seconds between sampled clips (then in-between ones where songs change)
min_hits = 2                # a song must match in this many clips to count
max_avg_track_len = 600     # tracklist with fewer tracks than duration/this = incomplete
# [playlist]
# max_entries = 25          # read only this many entries of a playlist (default: all; 25 for a YouTube Mix)
# [throttle]                # go easy on the home network (on unless you say otherwise; T switches it while downloading)
# enabled = true
# speed = 2.0               # MB/s cap, for Soulseek and for YouTube/SoundCloud each
# upload = 0.25             # MB/s cap for what other Soulseek users download from your share
# parallel = 2              # tracks downloading at once while throttled
# [convert]
# mp3 = true                # MP3 copy next to every FLAC/WAV/AIFF download (original is kept)
# bitrate = 320
# [youtube]
# fallback = true           # tracks not on Soulseek are taken from YouTube, saved as '... [YT].mp3'
# quality = "0"             # LAME VBR 0 (best) .. 9, or a bitrate such as "320"
# cookies = "~/cookies.txt"         # only if YouTube asks to sign in; or run once with --cookies FILE
# cookies_from_browser = "firefox"  # alternative: read cookies live from a browser
# [soundcloud]
# fallback = true           # then SoundCloud (full tracks only, no 30 s previews), saved as '... [SC].mp3'
# Optional fallback recognizers for clips Shazam misses (SoundHound has no public API):
# audd_token = ""           # https://audd.io (free quota)
# [identify.acrcloud]       # https://www.acrcloud.com (best for DJ sets; free trial)
# host = "identify-eu-west-1.acrcloud.com"
# access_key = ""
# access_secret = ""
"""

log = logging.getLogger("mixgrab")


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        CONFIG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        text = DEFAULT_CONFIG.format(
            download_dir=str(Path.home() / "Music" / "mixgrab").replace("\\", "/"),
            username=f"mixgrab_{secrets.token_hex(3)}",
            password=secrets.token_urlsafe(12),
        )
        # it holds the Soulseek password: owner-only from the start
        with os.fdopen(os.open(CONFIG_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w",
                       encoding="utf-8") as f:
            f.write(text)
        print(f"Created config at {CONFIG_PATH}")
    with open(CONFIG_PATH, "rb") as f:
        return tomllib.load(f)


def setup_cookies(cfg: dict, args) -> None:
    """--cookies FILE (remembered), --cookies-from-browser, [youtube] config, or a saved cookies file."""
    yt = cfg.get("youtube", {})
    if args.cookies:
        src = Path(args.cookies).expanduser()
        if not src.is_file():
            raise SystemExit(f"cookies file not found: {src}")
        if src.resolve() != COOKIES_PATH.resolve():
            CONFIG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copyfile(src, COOKIES_PATH)
            os.chmod(COOKIES_PATH, 0o600)
            print(f"Saved YouTube cookies to {COOKIES_PATH}; later runs use them automatically.")
    browser = args.cookies_from_browser or yt.get("cookies_from_browser")
    if args.cookies:                    # given on the command line: it beats the config file
        file = str(COOKIES_PATH)
    else:
        file = yt.get("cookies") or (str(COOKIES_PATH) if COOKIES_PATH.is_file() else None)
    if browser and not args.cookies:
        use_cookies(browser=browser)
    elif file:
        use_cookies(file=os.path.expanduser(file))


def export_cookies(browser: str | None) -> int:
    """--export-cookies: find signed-in YouTube cookies in a browser and save them as cookies.txt."""
    from .tracklist import export_youtube_cookies
    print(f"Looking for YouTube cookies in {browser or 'your browsers'}…")
    try:
        r = export_youtube_cookies(COOKIES_PATH, browser, keep_signed_in=True)
    except RuntimeError as e:
        print("No usable YouTube cookies found:")
        print("\n".join("  " + line for line in str(e).splitlines()))
        print("\nSign in to youtube.com in Firefox (its cookies can always be read), close it, then run this again.\n"
              "Chrome and Edge lock their cookies while open, and newer Chrome encrypts them for itself only.")
        return 1
    if r.get("kept"):
        print(f"{r['browser']} isn't signed in to YouTube, so the signed-in cookies already in "
              f"{COOKIES_PATH} were kept. Sign in to youtube.com in that browser first to replace them.")
        return 1
    print(f"Found {r['cookies']} YouTube cookies in {r['browser']}"
          + ("" if r["signed_in"] else " (not signed in to YouTube, so they may not help)"))
    print(f"Saved to: {COOKIES_PATH}")
    print("mixgrab uses this file automatically. For the web app, upload this file with "
          "'Add YouTube cookies' in the sidebar.")
    return 0


def check() -> int:
    """Report what mixgrab needs and where it looks."""
    import platform
    from .identify import FFMPEG_HINT, find_ffmpeg
    ok = True
    print(f"mixgrab {__version__} on {platform.system()} {platform.machine()}")
    print(f"config:   {CONFIG_PATH} ({'exists' if CONFIG_PATH.exists() else 'created on first run'})")
    ff = find_ffmpeg(required=False)
    print(f"ffmpeg:   {ff or 'MISSING - install: ' + FFMPEG_HINT.get(sys.platform, 'apt install ffmpeg')}")
    ok &= bool(ff)
    js = shutil.which("deno") or shutil.which("node")
    print(f"JS:       {js or 'MISSING - YouTube needs deno or node: ' + ('winget install DenoLand.Deno' if sys.platform == 'win32' else 'brew install deno')}")
    ok &= bool(js)
    print(f"cookies:  {COOKIES_PATH if COOKIES_PATH.is_file() else 'none (only needed if YouTube asks you to sign in)'}")
    try:
        cfg = load_config() if CONFIG_PATH.exists() else None
        if cfg:
            print(f"download: {os.path.expanduser(cfg['download_dir'])}")
            print(f"soulseek: {cfg['soulseek']['username']}")
    except Exception as e:
        print(f"config error: {e}")
        ok = False
    print("ready" if ok else "fix the MISSING items above")
    return 0 if ok else 1


def mix_folder(cfg: dict, title: str, create: bool = True) -> str:
    from .soulseek import safe_name
    d = os.path.join(os.path.expandvars(os.path.expanduser(cfg["download_dir"])), safe_name(title))
    if create:
        os.makedirs(d, exist_ok=True)
    return d


def parse_only(spec: str) -> set[int]:
    """--only '3,5,9-12' -> {3, 5, 9, 10, 11, 12}. Raises ValueError with a readable message."""
    keep = set()
    for part in (p.strip() for p in spec.split(",")):
        if not part:
            continue
        lo, sep, hi = part.partition("-")
        if not lo.strip().isdigit() or (sep and not hi.strip().isdigit()):
            raise ValueError(f"--only takes track numbers like 3,5,9-12, not {part!r}")
        a, b = int(lo), int(hi) if sep else int(lo)
        if b < a or b - a > 10_000:
            raise ValueError(f"--only: {part!r} isn't a valid range")
        keep.update(range(a, b + 1))
    if not keep:
        raise ValueError("--only needs at least one track number")
    return keep


async def run(args) -> int:
    from .keys import Keys
    with Keys(lambda ch: None) as keys:        # _run sets what a key does, once the throttle exists
        return await _run(args, keys)


def make_throttle(cfg: dict, args):
    from .throttle import Throttle
    from .ui import console, esc
    enabled = False if args.no_throttle else True if args.throttle else None
    try:
        th = Throttle(cfg, enabled)
    except (TypeError, ValueError) as e:
        console.print(f"[red]config.toml [throttle] has a bad value ({esc(str(e))}).[/]")
        return None
    return th


def throttle_warning(th, keys_ok: bool) -> None:
    from .ui import console, esc
    if not th.on:
        return
    how = "press [bold]T[/] while it downloads, or " if keys_ok else ""
    console.print(f"[yellow]Throttled[/] so the rest of your home network stays usable: {esc(th.describe())}.\n"
                  f"[dim]For full speed {how}run with [bold]--no-throttle[/] "
                  f"(always: [bold]\\[throttle] enabled = false[/] in {esc(str(CONFIG_PATH))}).[/]")


NO_TRACKS = "[red]No tracks found.[/] Pass --tracklist FILE with 'Artist - Title' lines, or try --identify."


class Session:
    """What one run shares between the tracklists it downloads (a mix, or all the parts of a playlist)."""

    def __init__(self, cfg: dict, args, th, note):
        from .engine import Engine
        self.cfg, self.args, self.th, self.note = cfg, args, th, note
        self.eng = Engine(cfg, None, th)       # fails early (no ffmpeg...) before anything connects
        self.dl = None

    async def connect(self) -> bool:
        """Log in to Soulseek. False: it failed and there is nothing to fall back to."""
        from .soulseek import Downloader
        from .ui import console, esc
        cfg = self.cfg
        dl = Downloader(cfg, os.path.expandvars(os.path.expanduser(cfg["download_dir"])), self.th)
        with console.status(f"Connecting to Soulseek as {cfg['soulseek']['username']}…"):
            try:
                await dl.__aenter__()          # cleans up after itself when it fails
                self.dl = self.eng.dl = dl
            except Exception as e:
                if not (cfg["youtube"]["fallback"] or cfg["soundcloud"]["fallback"]):
                    console.print(f"[red]Soulseek login failed:[/] {esc(str(e))}")
                    return False
                console.print(f"[yellow]Soulseek login failed ({esc(str(e))}); using YouTube/SoundCloud only.[/]")
        return True

    async def disconnect(self) -> None:
        from .ui import console
        if not self.dl:
            return
        with console.status("Disconnecting…"):
            try:
                await self.dl.__aexit__(None, None, None)
            except Exception as e:             # the downloads are done: still write the playlist
                log.warning("Soulseek disconnect failed: %s", e)

    def _hook(self, ui) -> None:
        self.eng.on_status = ui.status
        if self.dl:
            self.dl.on_status = ui.status

    async def _one(self, ui, t, out_dir: str):
        from .engine import Fetched
        try:
            r = await self.eng.fetch(t, out_dir)
        except Exception as e:
            log.debug("[%02d] error", t.index, exc_info=True)
            r = Fetched(None, None, "", f"error: {e}")
        if r.path:
            note = os.path.splitext(r.path)[1].lstrip(".") + (" +mp3" if r.mp3 else "") + (SITES[r.source].tag if r.source in SITES else "")
            ui.status(t.index, "skip" if r.source == "cache" else "done", note=note)
        else:
            ui.status(t.index, "missing", note=r.msg)
        return r

    async def download(self, tracks: list, out_dir: str) -> dict:
        """Fetch a finished tracklist. Returns track index -> Fetched."""
        from .ui import DownloadProgress
        with DownloadProgress(tracks, footer=self.note) as ui:
            self._hook(ui)
            got = await asyncio.gather(*(self._one(ui, t, out_dir) for t in tracks))
        return {t.index: r for t, r in zip(tracks, got)}

    async def identify_and_download(self, tl: Tracklist, url: str, out_dir: str, work: str, why: str,
                                    pacer=None) -> tuple[dict, bool]:
        """Identify a mix from its audio and fetch each song as soon as it is recognised.
        Returns (track index -> Fetched, identification complete); tl.tracks holds the final list."""
        from .engine import file_no_on_disk, identify_into, renumber
        from .identify import song_key
        from .tracklist import Track
        from .ui import Board, console, esc, tracklist_table
        console.print(f"[yellow]Identifying songs from the audio[/] [dim]({esc(why)}); "
                      "each song downloads as soon as it is recognised[/]")
        # rows are keyed by the order songs turn up; files get their final number at the end
        rows: dict[str, tuple[Track, asyncio.Task]] = {}
        with Board(self.note) as board:
            self._hook(board.dl)

            def start(t, final: bool = False) -> Track:
                k = song_key(t)
                if k not in rows:
                    row = Track(len(rows) + 1, t.artist, t.title, t.start, t.length,
                                file_no=t.index if final else file_no_on_disk(out_dir, t))
                    board.dl.add(row, num=f"{t.index:02d}" if final else "··")
                    rows[k] = (row, asyncio.create_task(self._one(board.dl, row, out_dir)))
                return rows[k][0]

            for t in tl.tracks:                # the songs the tracklist already names go first
                start(t)
            try:
                maybe, complete = await identify_into(tl, url, work, self.cfg["identify"],
                                                      self.th.meter(board.id.on_audio), board.id.on_clips,
                                                      on_track=start, pacer=pacer)
            except BaseException:
                for _, task in rows.values():
                    task.cancel()
                await asyncio.gather(*(task for _, task in rows.values()), return_exceptions=True)
                raise
            board.id.note(f"done · {len(tl.tracks)} tracks" if complete
                          else "[yellow]stopped early: Shazam kept rate-limiting[/]")
            for t in tl.tracks:                # the final numbers; and any song the merge kept but never announced
                board.dl.number(start(t, final=True).index, t.index)
            await asyncio.gather(*(task for _, task in rows.values()))
        results = {}
        for t in tl.tracks:
            row, task = rows[song_key(t)]
            results[t.index] = renumber(out_dir, row, t, task.result())
        extra = [row for k, (row, _) in rows.items() if k not in {song_key(t) for t in tl.tracks}]
        if extra:                              # a near-duplicate the final merge dropped
            log.info("not in the final tracklist, left as is: %s", ", ".join(r.label for r in extra))
        identify_notes(maybe, complete)
        tracklist_table(tl)
        return results, complete


def identify_notes(maybe: list, complete: bool) -> None:
    from .ui import console, esc, fmt_ts
    if not complete:
        console.print("[yellow]Shazam kept rate-limiting, so identification stopped early.[/] "
                      "Run the same command again later: it carries on from where it stopped.")
    if maybe:
        console.print("[dim]Low-confidence (heard once, skipped):[/]")
        for h in maybe:
            console.print(f"[dim]  ~{fmt_ts(h.at)}  {esc(h.artist)} – {esc(h.title)}[/]")
    console.print()


def write_tracklist(out_dir: str, tl: Tracklist, url: str, extra: list[tuple[int, str]] = ()) -> None:
    """tracklist.txt; extra: more numbered lines (a playlist's albums and sets), sorted in with the songs."""
    lines = sorted([(t.index, t.label) for t in tl.tracks] + list(extra))
    with open(os.path.join(out_dir, "tracklist.txt"), "w", encoding="utf-8") as f:
        f.write(f"{tl.source_title}\n{url}\nsource: {tl.found_in}\n\n")
        f.writelines(f"{n:02d}. {label}\n" for n, label in lines)


def write_results(out_dir: str, tracks: list, results: dict, all_tracks: list) -> int:
    """playlist.m3u and missing.txt. Returns how many tracks are missing."""
    missing = [t for t in tracks if not results[t.index].path]
    write_m3u(out_dir, [(t, results[t.index].path) for t in all_tracks if t.index in results])
    with open(os.path.join(out_dir, "missing.txt"), "w", encoding="utf-8") as f:
        f.writelines(f"{t.index:02d}. {t.label}  ({results[t.index].msg})\n" for t in missing)
    return len(missing)


def write_m3u(out_dir: str, files: list) -> None:
    with open(os.path.join(out_dir, "playlist.m3u"), "w", encoding="utf-8") as f:
        f.write("#EXTM3U\n")
        for t, path in files:
            if path:
                f.write(f"#EXTINF:-1,{t.label}\n{os.path.relpath(path, out_dir).replace(os.sep, '/')}\n")


async def _run(args, keys) -> int:
    from .engine import identify_into, identify_reason, with_defaults
    from .ui import IdentifyProgress, ThrottleNote, console, esc, header, summary, tracklist_table
    cfg = with_defaults(load_config())
    th = make_throttle(cfg, args)
    if th is None:
        return 1
    keys.on_key = lambda ch: th.toggle() if ch.lower() == "t" else None
    note = ThrottleNote(th, keys.ok)
    if args.out:
        cfg["download_dir"] = args.out
    if args.no_youtube:
        cfg["youtube"]["fallback"] = False
    if args.no_soundcloud:
        cfg["soundcloud"]["fallback"] = False
    if args.no_mp3:
        cfg["convert"]["mp3"] = False
    keep = None
    if args.only:
        try:
            keep = parse_only(args.only)
        except ValueError as e:
            console.print(f"[red]{esc(str(e))}[/]")
            return 1
    limit = args.max_entries if args.max_entries is not None else cfg.get("playlist", {}).get("max_entries")
    if limit is not None and (type(limit) is not int or limit < 1):
        console.print("[red]The number of playlist entries must be a whole number, 1 or more[/] "
                      "(--max-entries, or \\[playlist] max_entries in config.toml).")
        return 1
    setup_cookies(cfg, args)

    try:
        with console.status("Reading the mix and looking for a tracklist (page, comments, MixesDB, MusicBrainz)…"):
            if args.tracklist:
                tl = load_tracklist_file(args.tracklist, args.title or "mix")
            else:
                tl = await asyncio.to_thread(fetch_tracklist, args.url, lambda *a: None, max_entries=limit)
    except LinkError as e:
        console.print(f"[red]{esc(str(e))}[/]")
        return 1
    except Exception as e:
        if not is_bot_check(e):
            raise
        console.print(BOT_HELP)
        return 3
    title = args.title or tl.source_title
    header(title, args.url)
    if tl.playlist and limit is None and is_youtube_mix(args.url):
        console.print(f"[dim]A YouTube Mix has no end, so only its first {MIX_ENTRIES} entries are taken "
                      "(--max-entries N for more or fewer). YouTube may pick others next time.[/]")
    if not args.dry_run:
        throttle_warning(th, keys.ok)
    if tl.parts:
        return await _run_playlist(cfg, args, th, note, tl, title, keep)

    out_dir = mix_folder(cfg, title, create=not args.dry_run)      # a dry run leaves the library alone
    work = work_folder(args, out_dir, title)
    ic = cfg["identify"]
    why = None if args.tracklist else identify_reason(tl, identify_mode(args, ic), ic)
    # download each song while the rest of the mix is still being identified; not for a dry run, nor
    # with --only (its numbers are the final ones, known only once identification is over)
    early = bool(why) and not args.dry_run and not keep
    id_complete = True

    if why and not early:
        console.print(f"[yellow]Identifying songs from the audio[/] [dim]({esc(why)})[/]")
        with IdentifyProgress() as ip:
            maybe, id_complete = await identify_into(tl, args.url, work, ic, th.meter(ip.on_audio), ip.on_clips)
        identify_notes(maybe, id_complete)

    tracks = tl.tracks
    if not early:
        tracklist_table(tl)
        if args.dry_run:
            if why and id_complete and not args.keep_audio:
                shutil.rmtree(work, ignore_errors=True)
            if not tl.tracks:
                console.print(NO_TRACKS)
                return 1
            return 0
        write_tracklist(out_dir, tl, args.url)
        if not tl.tracks:
            console.print(NO_TRACKS)
            return 1
        if keep:
            tracks = [t for t in tl.tracks if t.index in keep]
            if not tracks:
                console.print(f"[red]--only {esc(args.only)} matches none of the {len(tl.tracks)} tracks.[/]")
                return 1
        if tl.playlist:
            reuse_numbers(tracks, out_dir)

    s = Session(cfg, args, th, note)
    if not await s.connect():
        return 1
    try:
        if early:
            results, id_complete = await s.identify_and_download(tl, args.url, out_dir, work, why)
            tracks = tl.tracks
            if not tracks:
                console.print(NO_TRACKS)
                return 1
            write_tracklist(out_dir, tl, args.url)
        else:
            results = await s.download(tracks, out_dir)
    finally:
        await s.disconnect()

    if not args.keep_audio and id_complete:
        shutil.rmtree(os.path.join(out_dir, ".identify"), ignore_errors=True)
    missing = write_results(out_dir, tracks, results, tl.tracks)
    summary(tracks, results, out_dir)
    return 0 if not missing else 2


def identify_mode(args, ic: dict) -> str:
    return "always" if args.identify else "never" if (args.no_identify or not ic.get("auto", True)) else "auto"


def work_folder(args, out_dir: str, *names: str) -> str:
    """Where a mix's audio and clip answers go; names say which mix it is, for a dry run."""
    from .soulseek import safe_name
    if args.dry_run:
        return os.path.join(CONFIG_DIR, "identify", *(safe_name(n) for n in names))
    return os.path.join(out_dir, ".identify")


def reuse_numbers(tracks: list, out_dir: str) -> None:
    """A playlist changes between runs (a YouTube Mix every time): a song already here under another
    number keeps it, instead of being downloaded again."""
    from .engine import file_no_on_disk
    for t in tracks:
        t.file_no = file_no_on_disk(out_dir, t) or None


async def _run_playlist(cfg: dict, args, th, note, tl: Tracklist, title: str, keep) -> int:
    """A playlist with albums or sets in it: its songs go in the playlist's folder, each album or set in a
    subfolder. --only picks playlist entries. One set is identified at a time, all through one Pacer, so
    Shazam sees a single, evenly spaced listener however many sets there are."""
    from .engine import identify_into, identify_reason, load_identified, part_folders, save_identified, shazam_spent
    from .identify import SHAZAM_GAP, Pacer
    from .ui import IdentifyProgress, console, esc, fmt_ts, playlist_table, summary, tracklist_table
    folders = part_folders(tl.parts)                   # named before --only, so a folder never changes name
    songs = [t for t in tl.tracks if not keep or t.index in keep]
    parts = [p for p in tl.parts if not keep or p.index in keep]
    if not songs and not parts:
        console.print(f"[red]--only {esc(args.only)} matches none of the {len(tl.tracks) + len(tl.parts)} "
                      "playlist entries.[/]")
        return 1
    ic = cfg["identify"]
    mode = identify_mode(args, ic)

    lists: dict[int, Tracklist] = {}                   # part index -> its tracklist
    failed: dict[int, str] = {}                        # part index -> why it was left out or cut short
    blocked = False
    with console.status("") as st:
        for n, p in enumerate(parts, 1):
            if blocked:
                failed[p.index] = "YouTube asked to sign in"
                continue
            st.update(f"Opening the albums and sets, {n} of {len(parts)}: {esc(p.title)}")
            try:
                got = await asyncio.to_thread(open_part, p, lambda *a: None)
            except Exception as e:
                blocked = is_bot_check(e)
                failed[p.index] = "YouTube asked to sign in" if blocked else str(e).replace("ERROR: ", "")[:200]
                continue
            if got is None:                            # one long song after all
                songs.append(p.song)
            else:
                lists[p.index] = got
    if blocked:
        console.print(BOT_HELP)
    songs.sort(key=lambda t: t.index)
    parts = [p for p in parts if p.index in lists or p.index in failed]
    reasons = {i: identify_reason(l, mode, ic) for i, l in lists.items()}
    playlist_table(songs, parts, lists, failed, folders, tl.found_in)
    todo = [p for p in parts if reasons.get(p.index)]
    if todo:
        secs = sum(p.duration or lists[p.index].duration or 0 for p in todo)
        console.print(f"[yellow]{len(todo)} to identify from the audio[/] [dim]({fmt_ts(secs)} of it), one at a time, "
                      "after everything else. This can take a while; --no-identify skips it.[/]\n")
    # everything with a written tracklist first; the sets Shazam has to listen to last
    order = sorted((p for p in parts if p.index in lists), key=lambda p: (bool(reasons[p.index]), p.index))
    pacer = Pacer(SHAZAM_GAP)
    later = "Shazam kept rate-limiting; run the same command again later to identify the rest"

    def heading(p):
        console.print(f"\n[bold cyan]{p.index:02d}. {esc(p.title)}[/]")

    if args.dry_run:
        for p in order:
            heading(p)
            l, why = lists[p.index], reasons[p.index]
            work = work_folder(args, "", title, folders[p.index])
            if why and not load_identified(work, p.url, mode, l):
                if shazam_spent(pacer, ic):
                    failed[p.index] = later
                else:
                    try:
                        with IdentifyProgress() as ip:
                            maybe, complete = await identify_into(l, p.url, work, ic, th.meter(ip.on_audio),
                                                                  ip.on_clips, pacer=pacer)
                        identify_notes(maybe, complete)
                        if not complete:
                            failed[p.index] = later
                        elif not args.keep_audio:
                            save_identified(work, p.url, mode, l)
                    except Exception as e:
                        failed[p.index] = f"couldn't identify it: {str(e).replace('ERROR: ', '')[:200]}"
            tracklist_table(l)
        part_problems(parts, failed)
        return 0 if songs or any(l.tracks for l in lists.values()) else 1

    root = mix_folder(cfg, title)
    all_results: dict[int, tuple[str, list, dict]] = {}    # part index -> (folder, tracks, results)
    song_results: dict = {}
    s = Session(cfg, args, th, note)
    if not await s.connect():
        return 1
    try:
        if songs:
            reuse_numbers(songs, root)
            song_results = await s.download(songs, root)
        for p in order:
            heading(p)
            l, why = lists[p.index], reasons[p.index]
            out = os.path.join(root, folders[p.index])
            os.makedirs(out, exist_ok=True)
            work = work_folder(args, out)
            results = None
            if why and load_identified(work, p.url, mode, l):
                why = None
            if why and shazam_spent(pacer, ic):
                failed[p.index] = later
            elif why:
                try:
                    results, complete = await s.identify_and_download(l, p.url, out, work, why, pacer)
                    if not complete:
                        failed[p.index] = later
                    elif not args.keep_audio:
                        save_identified(work, p.url, mode, l)
                except Exception as e:                 # one bad set mustn't end the whole playlist
                    log.debug("identifying %s failed", p.title, exc_info=True)
                    failed[p.index] = f"couldn't identify it: {str(e).replace('ERROR: ', '')[:200]}"
            if results is None:
                tracklist_table(l)
                results = await s.download(l.tracks, out) if l.tracks else {}
            if not l.tracks:
                failed.setdefault(p.index, "no tracklist found")
            write_tracklist(out, l, p.url)
            write_results(out, l.tracks, results, l.tracks)
            all_results[p.index] = (out, l.tracks, results)
    finally:
        await s.disconnect()

    tl.tracks = songs
    write_tracklist(root, tl, args.url, [(p.index, f"{folders[p.index]}/") for p in parts])
    files = [(t.index, [(t, song_results[t.index].path)]) for t in songs] \
        + [(i, [(t, res[t.index].path) for t in tr]) for i, (_, tr, res) in all_results.items()]
    write_m3u(root, [f for _, group in sorted(files, key=lambda x: x[0]) for f in group])
    missing = [t for t in songs if not song_results[t.index].path]
    with open(os.path.join(root, "missing.txt"), "w", encoding="utf-8") as f:
        f.writelines(f"{t.index:02d}. {t.label}  ({song_results[t.index].msg})\n" for t in missing)
        f.writelines(f"{p.index:02d}. {p.title}  ({failed[p.index]})\n" for p in parts if p.index in failed)
    if songs:
        summary(songs, song_results, root)
    lost = len(missing)
    for p in parts:
        if p.index in all_results:
            out, tr, res = all_results[p.index]
            lost += sum(not res[t.index].path for t in tr)
            if tr:
                summary(tr, res, out)
    part_problems(parts, failed)
    return 2 if lost or failed else 0


def part_problems(parts: list, failed: dict[int, str]) -> None:
    from .ui import console, esc
    for p in parts:
        if p.index in failed:
            console.print(f"[yellow]{p.index:02d}. {esc(p.title)}[/] [dim]— {esc(failed[p.index])}[/]")


def sync(args) -> int:
    """mixgrab --sync [SOURCE] DEST: copy a folder (the library by default) to a USB drive or any
    other folder, only what is new or changed."""
    from rich.progress import BarColumn, DownloadColumn, Progress, TextColumn, TransferSpeedColumn
    from . import sync as sy
    from .ui import console, esc
    if len(args.sync) > 2:
        console.print("[red]--sync takes a destination, or a source and a destination.[/]")
        return 1
    if len(args.sync) == 2:
        library = sy.resolve_source(args.sync[0])
    else:
        library = os.path.expandvars(os.path.expanduser(args.out or load_config()["download_dir"]))
    if not os.path.isdir(library):
        console.print(f"[red]Source folder not found:[/] {esc(library)}")
        return 1
    dest = sy.resolve_dest(args.sync[-1], library)
    drive = os.path.splitdrive(dest)[0]
    if drive and not os.path.exists(drive + os.sep):
        console.print(f"[red]Drive {esc(drive)} isn't there.[/] Plug in the USB stick, or check the letter.")
        return 1
    if sy.overlaps(library, dest):
        console.print("[red]The source and the destination overlap.[/] Pick another folder or drive.")
        return 1
    dst = os.path.normcase(os.path.abspath(dest))
    if args.mirror and os.path.islink(dest):
        console.print("[red]--mirror won't run on a destination that is a link.[/] Give the real folder.")
        return 1
    if args.mirror and os.path.dirname(dst) == dst:
        console.print("[red]--mirror won't run on a whole drive.[/] Give a folder, e.g. D:\\Music.")
        return 1
    with console.status("Comparing the source with the destination…"):
        p = sy.plan(library, dest, mp3_only=args.mp3_only, mirror=args.mirror)
    console.print(f"[bold]{esc(library)}[/] → [bold]{esc(dest)}[/]")
    console.print(f"{len(p.copy)} to copy ({p.bytes / 1e6:,.0f} MB), {p.same} already there"
                  + (f", {len(p.remove)} in the destination but not in the source"
                     + (" (or replaced there by its MP3 copy)" if args.mp3_only else "") if args.mirror else "")
                  + (", MP3 copies instead of lossless files" if args.mp3_only else ""))
    probe = dest
    while not os.path.exists(probe) and os.path.dirname(probe) != probe:
        probe = os.path.dirname(probe)
    free = shutil.disk_usage(probe).free
    if p.bytes > free:
        console.print(f"[red]Not enough space:[/] needs {p.bytes / 1e6:,.0f} MB, the drive has {free / 1e6:,.0f} MB free."
                      + ("" if args.mp3_only else " Try --mp3-only."))
        return 1
    if args.dry_run:
        for src, _, size in p.copy[:40]:
            console.print(f"  [green]+[/] {esc(os.path.relpath(src, library))} [dim]{size / 1e6:.1f} MB[/]")
        for f in p.remove[:40]:
            console.print(f"  [red]-[/] {esc(os.path.relpath(f, dest))}")
        if len(p.copy) > 40 or len(p.remove) > 40:
            console.print("  [dim]…[/]")
        return 0
    if p.remove:
        if not sys.stdin.isatty():
            console.print("[red]--mirror would delete files; run it in a terminal to confirm.[/]")
            return 1
        try:
            ans = console.input(f"[yellow]Delete {len(p.remove)} files from {esc(dest)} that aren't in the source?[/] [y/N] ")
        except EOFError:
            ans = ""
        if ans.strip().lower() not in ("y", "yes"):
            console.print("[dim]Nothing deleted.[/]")
            p.remove = []
    if not (p.copy or p.remove or p.playlists):
        console.print("[green]Already in sync.[/]")
        return 0
    speed = args.sync_speed
    if speed is None and CONFIG_PATH.exists():      # [sync] speed in config.toml; never create a config just for this
        speed = load_config().get("sync", {}).get("speed", 0)
    try:
        speed = float(speed or 0)
    except (TypeError, ValueError):
        console.print(f"[red]sync speed must be a number of MB/s, not {esc(str(speed))}.[/]")
        return 1
    if speed < 0:
        console.print("[red]sync speed can't be negative.[/]")
        return 1
    sy.go_easy()                                    # lowest I/O priority: the mouse and keyboard come first
    if speed:
        console.print(f"[dim]Copying at up to {speed:g} MB/s.[/]")
    with Progress(TextColumn("{task.description}"), BarColumn(bar_width=30), DownloadColumn(),
                  TransferSpeedColumn(), TextColumn("[dim]{task.fields[name]}"), console=console) as bar:
        task = bar.add_task("Copying", total=p.bytes or 1, name="")
        errors = sy.run(p, dest, lambda done, name: bar.update(task, completed=done, name=name[:50]), speed=speed)
    for f, e in errors[:20]:
        console.print(f"  [red]✗[/] {esc(os.path.relpath(f, library) if f.startswith(library) else f)} [dim]— {esc(e)}[/]")
    if len(errors) > 20:
        console.print(f"  [dim]… and {len(errors) - 20} more[/]")
    done = [f"copied {p.copied}"] + ([f"deleted {p.removed}"] if p.remove else []) \
        + ([f"rewrote {p.rewritten} playlists"] if p.playlists else []) \
        + ([f"kept {len(p.kept)} the source has after all"] if p.kept else [])
    console.print(f"[bold {'yellow' if errors else 'green'}]Synced:[/] " + ", ".join(done)
                  + (f", {len(errors)} failed" if errors else "")
                  + (". [dim]Eject the drive before unplugging it.[/]"
                     if os.path.splitdrive(os.path.abspath(library))[0].lower() != os.path.splitdrive(dst)[0].lower()
                     else "."))
    return 2 if errors else 0


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(prog="mixgrab", description=__doc__)
    p.add_argument("url", nargs="?", help="YouTube video/playlist, SoundCloud or Mixcloud URL")
    p.add_argument("--version", action="version", version=f"mixgrab {__version__}")
    p.add_argument("--check", action="store_true", help="check ffmpeg, JS runtime, cookies and config, then exit")
    p.add_argument("--cookies", metavar="FILE", help="YouTube cookies.txt (saved and reused) if YouTube asks to sign in")
    p.add_argument("--cookies-from-browser", metavar="BROWSER",
                   help="read YouTube cookies from firefox, safari, edge, chrome, brave…")
    p.add_argument("--out", help="download root (overrides config)")
    p.add_argument("--title", help="folder name for this mix or playlist")
    p.add_argument("--tracklist", help="text file with 'Artist - Title' lines (skip auto-detection)")
    p.add_argument("--identify", action="store_true", help="always identify songs from the audio")
    p.add_argument("--no-identify", action="store_true", help="never identify from audio")
    p.add_argument("--only", help="track numbers to download, e.g. 1,4,7 or 3-9 (for a playlist: its entries)")
    p.add_argument("--max-entries", type=int, metavar="N",
                   help=f"read only the first N entries of a playlist (default: all; {MIX_ENTRIES} for an endless YouTube Mix)")
    p.add_argument("--dry-run", action="store_true", help="show the tracklist, don't download")
    p.add_argument("--keep-audio", action="store_true", help="keep the downloaded mix audio")
    p.add_argument("--no-youtube", action="store_true", help="don't fall back to YouTube for tracks Soulseek lacks")
    p.add_argument("--no-soundcloud", action="store_true", help="don't fall back to SoundCloud for tracks Soulseek lacks")
    p.add_argument("--no-mp3", action="store_true", help="don't make MP3 copies of lossless downloads")
    p.add_argument("--no-throttle", action="store_true",
                   help="download at full speed. By default mixgrab caps its speed and downloads fewer tracks at "
                        "once so the home network stays usable; T switches this while downloading")
    p.add_argument("--throttle", action="store_true", help="throttle even if config.toml turns it off")
    p.add_argument("--sync", nargs="+", metavar="PATH",
                   help="--sync DEST copies the library, --sync SOURCE DEST copies any folder; only new or changed "
                        "files, then exit. A bare drive letter as DEST (D or D:) means D:/<source folder name>")
    p.add_argument("--mp3-only", action="store_true", help="with --sync: send the MP3 copy instead of FLAC/WAV when there is one")
    p.add_argument("--mirror", action="store_true", help="with --sync: also delete files in DEST that the source no longer has (asks first)")
    p.add_argument("--sync-speed", type=float, metavar="MB",
                   help="with --sync: copy at most this many MB/s (e.g. 10) if the mouse or keyboard stalls "
                        "during a sync; 0 = no cap. Set it once in config.toml as [sync] speed = 10")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--export-cookies", nargs="?", const="auto", metavar="BROWSER",
                   help="find your YouTube cookies in a browser (all of them, or the one named), save them to "
                        f"{COOKIES_PATH} for mixgrab and for uploading to the web app, then exit")
    args = p.parse_args()
    if args.check:
        sys.exit(check())
    if args.export_cookies:
        sys.exit(export_cookies(None if args.export_cookies == "auto" else args.export_cookies))
    if args.sync:
        sys.exit(sync(args))
    if not args.url:
        p.print_help()
        sys.exit(1)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING,
                        format="%(asctime)s %(name)s %(message)s", datefmt="%H:%M:%S")
    for noisy in ("aioslsk", "asyncio", "aiohttp", "aiohttp_retry", "shazamio"):
        logging.getLogger(noisy).setLevel(logging.DEBUG if args.verbose else logging.CRITICAL)
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
