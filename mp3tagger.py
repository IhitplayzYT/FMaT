"""
mp3tagger - quick TUI for renaming MP3s to SongName-Artist-Identifiers.mp3
and auto writing proper ID3 title/artist tags

Install:   pip install textual mutagen textual-image pillow
Run:       python mp3tagger.py [folder_or_file] [-r]
    -r: recursively iterate over a directory

Navigation
  esc: Leave the current pane
    arrows/hjkl: to move between panes
    enter: enter the selected pane
  tab/shift+tab: next / previous pane
  ctrl+s: apply (tags and rename) and go to the next file
  ctrl+n: skip file
  f5: research for query
  ctrl+f: search box
  ctrl+q: Quit
"""

from __future__ import annotations
import argparse
import io
import json
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from dataclasses import dataclass
from mutagen.easyid3 import EasyID3
from mutagen.id3 import ID3NoHeaderError
from mutagen.mp3 import EasyMP3
from rich.text import Text
try:                             
    from PIL import Image as PILImage
    from textual_image.widget import Image as TermImage 
    HAVE_ART = True
except Exception:       
    PILImage = TermImage = None
    HAVE_ART = False
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import (Button, DataTable, Footer, Header, Input, OptionList, SelectionList, Static)
from textual.widgets.option_list import Option
from textual.widgets.selection_list import Selection

SEP = "-"            # between SONG / ARTIST / IDENTIFIERS
ARTIST_JOIN = "+"    # between several artists in the filename
IDENT_JOIN = "_"     # between several identifiers in the filename
PREFETCH = 5         # how many upcoming files to search in the background
USER_AGENT = "mp3tagger/1.1 (personal tagging tool)"
HTTP_TIMEOUT = 8
ART_PREFETCH = 10    # cover images fetched in the background per result list
ART_SIZE = 300      
MB_MIN_GAP = 1.1     # MusicBrainz allow only 1 req/s

IDENTIFIERS = [
    "slowed", "sped up", "reverb", "acoustic", "live", "remix", "instrumental",
    "lofi", "cover", "remastered", "8D", "bass boosted", "nightcore", "mashup",
    "unplugged", "extended", "radio edit", "demo",
]

# words in the og fname that auto selects the identifiers
IDENT_HINTS = {
    "slowed": "slowed", "sped": "sped up", "speed up": "sped up", "reverb": "reverb",
    "acoustic": "acoustic", "live": "live", "remix": "remix",
    "instrumental": "instrumental", "lofi": "lofi", "lo fi": "lofi", "cover": "cover",
    "remaster": "remastered", "remastered": "remastered", "8d": "8D",
    "bass boost": "bass boosted", "bass boosted": "bass boosted",
    "nightcore": "nightcore", "mashup": "mashup", "unplugged": "unplugged",
}

# Consider as artists is unknown
JUNK_ARTISTS = {"", "misc", "unknown", "unknown artist", "various", "various artists","<unknown>", "artist", "n/a", "none","na"}

# Regex to clean the fname and artists and song name
ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
JUNK = re.compile(
    r"\(.*?\)|\[.*?\]|official|lyrics?|lyrical|video|audio|full song|\bhd\b|\bhq\b|4k|"
    r"320\s*kbps|128\s*kbps|\.com|www\.\S+|\bft\.?|\bfeat\.?",
    re.IGNORECASE,
)


@dataclass
class Hit:
    song: str
    artist: str
    album: str
    source: str
    art: tuple = ()  

# Converts camel cased to space seperated for auto queries being formed better
def spaced(s: str) -> str:
    return re.sub(r"[_]+", " ",re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s))

def clean_guess(stem: str) -> str:
    s = re.sub(r"^\s*\d{1,3}\s*[-._)]\s*", "", stem)          # leading track number
    s = JUNK.sub(" ", spaced(s))
    return re.sub(r"\s+", " ", s).strip(" -")

# Returns a list of idents the fname contains
def detect_idents(stem: str) -> list[str]:
    low = re.sub(r"[-_.]+", " ", spaced(stem)).lower()
    return sorted({v for k, v in IDENT_HINTS.items() if re.search(rf"\b{re.escape(k)}\b", low)})

# Convert to a non space co0ntaingin fname
def pascal(s: str) -> str:
    s = re.sub(r"[-_]+", " ",ILLEGAL.sub("", s))
    return "".join(w[:1].upper() + w[1:] for w in s.split()).strip(".")

def build_stem(song: str, artist: str, idents: list[str]) -> str:
    names = [n for n in re.split(r"\s*(?:,|&|;|\+|\bfeat\.?|\bft\.?)\s*", artist, flags=re.IGNORECASE) if n.strip()]
    return SEP.join(p for p in  [pascal(song),ARTIST_JOIN.join(filter(None, (pascal(n) for n in names))),IDENT_JOIN.join(filter(None, (pascal(i) for i in idents)))] if p)


def _get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8"))


def search_itunes(q: str) -> list[Hit]:
    url = "https://itunes.apple.com/search?" + urllib.parse.urlencode({"term": q, "entity": "song", "limit": 8})
    return [
        Hit(r.get("trackName", ""), r.get("artistName", ""),r.get("collectionName", ""), "iTunes",(r["artworkUrl100"].replace("100x100bb", "600x600bb"),)if r.get("artworkUrl100") else ())
        for r in _get_json(url).get("results", []) if r.get("trackName")
    ]

def search_musicbrainz(q: str) -> list[Hit]:
    url = "https://musicbrainz.org/ws/2/recording?" + urllib.parse.urlencode({"query": q, "fmt": "json", "limit": 8})
    hits = []
    for rec in _get_json(url).get("recordings", []):
        artist = "".join(c.get("name", "") + c.get("joinphrase", "") for c in rec.get("artist-credit", [])).strip()
        rels = rec.get("releases") or [{}]
        art = tuple(f"https://coverartarchive.org/release/{r['id']}/front-250" for r in rels[:3] if r.get("id"))
        hits.append(Hit(rec.get("title", ""), artist, rels[0].get("title", ""),"MusicBrainz", art))
    return hits


def download_art(urls: tuple):
    if not HAVE_ART: return None
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r: data = r.read()
            img = PILImage.open(io.BytesIO(data))
            img.thumbnail((ART_SIZE, ART_SIZE))
            return img.convert("RGB")
        except Exception:
            continue
    return None

# Read id3 tags
def read_tags(path: Path) -> tuple[str, str]:
    try:
        t = EasyMP3(path).tags
        if t: return (t.get("title", [""])[0], t.get("artist", [""])[0])
    except Exception: pass
    return "", ""

# Write id3 tags
def write_tags(path: Path, song: str, artist: str) -> None:
    try:
        tags = EasyID3(path)
    except ID3NoHeaderError:
        tags = EasyID3()
    tags["title"] = song
    tags["artist"] = artist
    tags.save(path, v2_version=3)

# Generate a unique fname fi duplicates
def unique_path(target: Path, current: Path) -> Path:
    if target == current or not target.exists(): return target
    n = 1
    while True:
        cand = target.with_name(f"{target.stem}({n}){target.suffix}")
        if cand == current or not cand.exists(): return cand
        n += 1


def analyse(path: Path) -> tuple[str, str, str, str, str]:
    """-> (tag_song, tag_artist, query, song_prefill, artist_prefill)"""
    tag_song, tag_artist = read_tags(path)
    guess = clean_guess(path.stem)
    real_artist = "" if tag_artist.strip().lower() in JUNK_ARTISTS else tag_artist.strip()
    if real_artist and tag_song.strip():
        query = f"{real_artist} {clean_guess(tag_song)}".strip()
        return tag_song, tag_artist, query, tag_song.strip(), real_artist
    song, artist = guess, ""
    if " - " in guess:artist, song = (x.strip() for x in guess.split(" - ", 1))
    return tag_song, tag_artist, guess.replace(" - ", " "), song, artist


# --------------------------------------------------------------- navigation --
ORDER = ["files", "query", "results", "song", "artist", "idents", "custom", "buttons"]
NAV = {
    "files":   {"right": "query"},
    "query":   {"left": "files", "down": "results"},
    "results": {"left": "files", "up": "query", "down": "song"},
    "song":    {"left": "files", "up": "results", "right": "artist", "down": "idents"},
    "artist":  {"left": "song", "up": "results", "down": "custom"},
    "idents":  {"left": "files", "up": "song", "right": "custom"},
    "custom":  {"left": "idents", "up": "artist", "down": "buttons"},
    "buttons": {"left": "idents", "up": "custom"},
}
FOCUSABLE = "Input, DataTable, OptionList, SelectionList, Button"

class Pane(Vertical, can_focus=True):
    BINDINGS = [Binding("enter,space", "enter_pane", "Enter pane"),Binding("up,k", "go('up')", "Up", show=False),Binding("down,j", "go('down')", "Down", show=False),Binding("left,h", "go('left')", "Left", show=False),Binding("right,l", "go('right')", "Right", show=False)]
    def __init__(self, *children, title: str = "", **kw):
        super().__init__(*children, **kw)
        self.border_title = title

    def inner(self):
        for w in self.query(FOCUSABLE): return w
        return None

    def action_enter_pane(self) -> None:
        w = self.inner()
        if w: w.focus()

    def action_go(self, direction: str) -> None:
        target = NAV.get((self.id or "")[2:], {}).get(direction)
        if target: self.app.query_one(f"#p-{target}", Pane).focus()


class Mp3Tagger(App):
    TITLE = "mp3tagger"
    CSS = """
    #body { height: 1fr; }
    Pane { border: round $primary 50%; height: auto; }
    Pane:focus-within { border: round $accent; }
    Pane:focus { border: heavy $warning; }
    Pane Input { border: none; height: 1; padding: 0 1; background: transparent; }
    Pane Input:focus { background: $boost; }
    Pane DataTable, Pane OptionList, Pane SelectionList {
        border: none; background: transparent; }
    Pane Button { border: none; height: 1; min-width: 18; margin-right: 1; }
    #p-files { width: 40; height: 1fr; }
    #files { height: 1fr; }
    #main { width: 1fr; padding: 0 1; }
    #current { height: auto; margin-bottom: 1; }
    #p-results { height: 14; }
    #res-row { height: 1fr; }
    #results { width: 1fr; height: 1fr; }
    #art-box { width: 26; height: 1fr; padding-left: 1; }
    #art { width: 1fr; height: 1fr; }
    #art-note { height: 1; color: $text-muted; }
    #names { height: auto; }
    #names Pane { width: 1fr; }
    #lower { height: 1fr; }
    #p-idents { width: 30; height: 1fr; }
    #idents { height: 1fr; }
    #side { width: 1fr; padding-left: 1; }
    #preview { height: auto; margin: 1 0; padding: 1; border: round $success; }
    #status { height: auto; color: $text-muted; }
    #buttons { height: 1; }
    """
    BINDINGS = [
        Binding("escape", "nav_mode", "Navigate panes", priority=True),
        Binding("tab", "cycle(1)", "Next pane", priority=True, show=False),
        Binding("shift+tab", "cycle(-1)", "Prev pane", priority=True, show=False),
        Binding("ctrl+s,f2", "apply", "Apply & next", priority=True),
        Binding("ctrl+n,f3", "skip", "Skip", priority=True),
        Binding("ctrl+f,f4", "focus_query", "Search box", priority=True),
        Binding("f5", "research", "Re-search", priority=True),
    ]

    def __init__(self, files: list[Path]):
        super().__init__()
        self.files = files
        self.done: set[Path] = set()
        self.index = 0
        self.hits: list[Hit] = []
        self.token = 0
        self.cache: dict[str, dict[str, Future]] = {}
        self.pool = ThreadPoolExecutor(max_workers=4)
        self.mb_pool = ThreadPoolExecutor(max_workers=1)   # serialises MusicBrainz
        self.art_pool = ThreadPoolExecutor(max_workers=4)  # cover images
        self.art_cache: dict[str, Future] = {}
        self._art_lock = threading.Lock()
        self._art_key: str | None = None
        self._mb_last = 0.0
        self._main_thread = threading.get_ident()

    # ---- layout
    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="body"):
            yield Pane(OptionList(id="files"), title="Files", id="p-files")
            with Vertical(id="main"):
                yield Static(id="current")
                yield Pane(Input(placeholder="search query (Enter to search)", id="query"),
                           title="Search", id="p-query")
                yield Pane(Horizontal(
                    DataTable(id="results", cursor_type="row", zebra_stripes=True),
                    Vertical(*([TermImage(id="art")] if HAVE_ART else []),
                             Static(id="art-note"), id="art-box"),
                    id="res-row"), title="Results", id="p-results")
                with Horizontal(id="names"):
                    yield Pane(Input(placeholder="Song name", id="song"),
                               title="Song (ID3 title)", id="p-song")
                    yield Pane(Input(placeholder="Artist(s)", id="artist"),
                               title="Artist (ID3)", id="p-artist")
                with Horizontal(id="lower"):
                    yield Pane(SelectionList[str](*[Selection(i, i) for i in IDENTIFIERS],
                                                  id="idents"),
                               title="Identifiers (Space)", id="p-idents")
                    with Vertical(id="side"):
                        yield Pane(Input(placeholder="extra, comma separated", id="custom"),
                                   title="Extra identifiers", id="p-custom")
                        yield Static(id="preview")
                        yield Pane(Horizontal(
                            Button("Apply (Ctrl+S)", variant="success", id="apply"),
                            Button("Skip (Ctrl+N)", id="skip"), id="buttons"),
                            title="Actions", id="p-buttons")
                        yield Static(id="status")
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = (f"{len(self.files)} files  |  Esc: select panes (arrows/hjkl, Enter to dive in)  |  Tab: next pane")
        table = self.query_one("#results", DataTable)
        table.add_columns("Song", "Artist", "Album", "Source")
        self.refresh_file_list()
        if self.files: self.load_file(0)

    def on_unmount(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.mb_pool.shutdown(wait=False, cancel_futures=True)
        self.art_pool.shutdown(wait=False, cancel_futures=True)

    def post(self, fn, *args) -> None:
        """Run fn on UI thread"""
        if threading.get_ident() == self._main_thread: fn(*args)
        else:
            try: self.call_from_thread(fn, *args)
            except Exception: pass

    def pane_of(self, widget) -> Pane | None:
        if widget is None: return None
        for w in widget.ancestors_with_self:
            if isinstance(w, Pane): return w
        return None

    def action_nav_mode(self) -> None:
        pane = self.pane_of(self.focused)
        if pane is None: self.query_one("#p-results", Pane).focus()
        elif self.focused is not pane: pane.focus()

    def action_cycle(self, step: int) -> None:
        panes = [self.query_one(f"#p-{k}", Pane) for k in ORDER]
        cur = self.pane_of(self.focused)
        idx = panes.index(cur) if cur in panes else -1
        nxt = panes[(idx + step) % len(panes)]
        if self.focused is not None and self.focused is not cur: nxt.action_enter_pane()
        else: nxt.focus()

    def action_focus_query(self) -> None: self.query_one("#query", Input).focus()

    def refresh_file_list(self) -> None:
        ol = self.query_one("#files", OptionList)
        ol.clear_options()
        ol.add_options([Option(Text(("✓ " if p in self.done else "  ") + p.name, no_wrap=True, overflow="ellipsis")) for p in self.files])
        if self.files: ol.highlighted = self.index

    @on(OptionList.OptionSelected, "#files")
    def _pick_file(self, event: OptionList.OptionSelected) -> None: self.load_file(event.option_index)

    # ---- loading a file
    def load_file(self, i: int) -> None:
        self.index = i
        path = self.files[i]
        tag_song, tag_artist, query, song, artist = analyse(path)
        cur = Text()
        cur.append(f"{i + 1}/{len(self.files)}  ", style="bold")
        cur.append(path.name, style="bold cyan")
        cur.append(f"\nID3 now: title={tag_song or '-'} | artist={tag_artist or '-'}",style="dim")
        self.query_one("#current", Static).update(cur)
        self.query_one("#song", Input).value = song
        self.query_one("#artist", Input).value = artist
        self.query_one("#custom", Input).value = ""
        sel = self.query_one("#idents", SelectionList)
        sel.deselect_all()
        for ident in detect_idents(path.stem): sel.select(ident)
        self.query_one("#query", Input).value = query
        self.query_one("#files", OptionList).highlighted = i
        self.update_preview()
        self.query_one("#results", DataTable).focus() 
        self.start_search(query)
        self.prefetch()

    # Searching
    def _mb_job(self, q: str) -> list[Hit]:
        wait = MB_MIN_GAP - (time.monotonic() - self._mb_last)
        if wait > 0: time.sleep(wait)
        try: hits = search_musicbrainz(q)
        finally: self._mb_last = time.monotonic()
        self.prefetch_art(hits)
        return hits

    def _itunes_job(self, q: str) -> list[Hit]:
        hits = search_itunes(q)
        self.prefetch_art(hits)
        return hits

    def fetch(self, q: str, force: bool = False) -> dict[str, Future]:
        q = q.strip()
        if force: self.cache.pop(q, None)
        entry = self.cache.setdefault(q, {})
        jobs = {"iTunes": lambda: self.pool.submit(self._itunes_job, q),"MusicBrainz": lambda: self.mb_pool.submit(self._mb_job, q)}
        for name, submit in jobs.items():
            f = entry.get(name)
            if f is None or (f.done() and (f.cancelled() or f.exception())): entry[name] = submit()
        return entry

    def prefetch(self) -> None:
        n, got = len(self.files), 0
        for step in range(1, n):
            p = self.files[(self.index + step) % n]
            if p in self.done: continue
            self.fetch(analyse(p)[2])
            got += 1
            if got >= PREFETCH: break

    def start_search(self, q: str, force: bool = False) -> None:
        self.token += 1
        token, q = self.token, q.strip()
        self.query_one("#results", DataTable).clear()
        self.hits = []
        if not q:
            self.set_status("Type a query and press Enter.")
            return
        entry = self.fetch(q, force)
        for f in entry.values():
            if not f.done():
                f.add_done_callback(lambda _f, q=q, t=token: self.post(self.render_results, q, t))
        self.render_results(q, token)

    def render_results(self, q: str, token: int) -> None:
        if token != self.token: return
        entry = self.cache.get(q, {})
        hits: list[Hit] = []
        errors, pending = [], []
        for name, f in entry.items():
            if not f.done(): pending.append(name)
            elif f.cancelled() or f.exception(): errors.append(name)
            else: hits += f.result()
        seen, uniq = set(), []
        for h in hits:
            k = (h.song.lower(), h.artist.lower(), h.album.lower())
            if k not in seen:
                seen.add(k)
                uniq.append(h)
        self.hits = uniq
        table = self.query_one("#results", DataTable)
        prev = table.cursor_row if table.row_count else 0
        table.clear()
        for n, h in enumerate(uniq): table.add_row(h.song, h.artist, h.album, h.source, key=str(n))
        if uniq: table.move_cursor(row=min(prev, len(uniq) - 1))
        self.show_art()
        msg = f"{len(uniq)} results." if uniq else ("" if pending else "No results - edit the query or type manually.")
        if pending: msg += f" (still waiting for {', '.join(pending)}...)"
        if errors: msg += f" (failed: {', '.join(errors)} - F5 retries)"
        self.set_status(msg.strip())

    @on(Input.Submitted, "#query")
    def _query_submitted(self, event: Input.Submitted) -> None:
        self.start_search(event.value)
        self.query_one("#results", DataTable).focus()

    @on(DataTable.RowSelected, "#results")
    def _use_hit(self, event: DataTable.RowSelected) -> None:
        h = self.hits[int(event.row_key.value)]
        self.query_one("#song", Input).value = h.song
        self.query_one("#artist", Input).value = h.artist
        self.query_one("#idents", SelectionList).focus()

    # Get a future awaiting of song art
    def art_future(self, hit: Hit) -> Future | None:
        if not (HAVE_ART and hit.art): return None
        key = hit.art[0]
        with self._art_lock:
            f = self.art_cache.get(key)
            if f is None:
                try: f = self.art_pool.submit(download_art, hit.art)
                except RuntimeError: return None
                self.art_cache[key] = f
        return f

    def prefetch_art(self, hits: list[Hit]) -> None:
        for h in hits[:ART_PREFETCH]: self.art_future(h)

    def set_art(self, img, note: str) -> None:
        if HAVE_ART: self.query_one("#art", TermImage).image = img
        self.query_one("#art-note", Static).update(Text(note, no_wrap=True,overflow="ellipsis"))

    def show_art(self) -> None:
        if not HAVE_ART:
            self.set_art(None, "pip install textual-image pillow")
            return
        table = self.query_one("#results", DataTable)
        row = table.cursor_row if table.row_count else -1
        if not (0 <= row < len(self.hits)):
            self._art_key = None
            self.set_art(None, "")
            return
        hit = self.hits[row]
        fut = self.art_future(hit)
        self._art_key = hit.art[0] if hit.art else f"none:{row}"
        if fut is None: self.set_art(None, "no artwork")
        elif fut.done(): self.apply_art(self._art_key, hit, fut)
        else: 
            self.set_art(None, "loading artwork...")
            fut.add_done_callback(lambda f, k=self._art_key, h=hit: self.post(self.apply_art, k, h, f))

    def apply_art(self, key: str, hit: Hit, fut: Future) -> None:
        if key != self._art_key: return
        img = None if fut.cancelled() or fut.exception() else fut.result()
        self.set_art(img, (hit.album or hit.source) if img else "no artwork")

    @on(DataTable.RowHighlighted, "#results")
    def _row_highlighted(self) -> None: self.show_art()

    @on(Input.Submitted, "#song")
    def _song_enter(self) -> None: self.query_one("#artist", Input).focus()

    @on(Input.Submitted, "#artist")
    def _artist_enter(self) -> None: self.query_one("#idents", SelectionList).focus()

    @on(Input.Submitted, "#custom")
    def _custom_enter(self) -> None: self.action_apply()

    def current_idents(self) -> list[str]:
        picked = set(self.query_one("#idents", SelectionList).selected)
        extra = [x.strip() for x in self.query_one("#custom", Input).value.split(",") if x.strip()]
        return [i for i in IDENTIFIERS if i in picked] + extra

    def update_preview(self) -> None:
        if not self.files: return
        song = self.query_one("#song", Input).value
        artist = self.query_one("#artist", Input).value
        stem = build_stem(song, artist, self.current_idents())
        t = Text()
        t.append("New file name:\n", style="dim")
        t.append((stem or "...") + ".mp3", style="bold green")
        t.append(f"\n\nID3 title : {song.strip() or '-'}\nID3 artist: {artist.strip() or '-'}", style="dim")
        self.query_one("#preview", Static).update(t)

    @on(Input.Changed, "#song, #artist, #custom")
    def _changed(self) -> None: self.update_preview()

    @on(SelectionList.SelectedChanged, "#idents")
    def _sel_changed(self) -> None: self.update_preview()

    def set_status(self, msg: str) -> None: self.query_one("#status", Static).update(Text(msg))

    def action_research(self) -> None: self.start_search(self.query_one("#query", Input).value, force=True)

    def action_skip(self) -> None: self.advance()

    def action_apply(self) -> None:
        if not self.files: return
        song = self.query_one("#song", Input).value.strip()
        artist = self.query_one("#artist", Input).value.strip()
        if not song or not artist:
            self.set_status("Song and artist are both required.")
            return
        path = self.files[self.index]
        try:
            write_tags(path, song, artist)
            new = unique_path(path.with_name(build_stem(song, artist, self.current_idents()) + ".mp3"),path)
            if new != path: path.rename(new)
        except Exception as e:
            self.set_status(f"Failed: {e}")
            return
        self.files[self.index] = new
        self.done.add(new)
        self.notify(f"Saved: {new.name}")
        self.advance()

    def advance(self) -> None:
        n = len(self.files)
        for step in range(1, n + 1):
            j = (self.index + step) % n
            if self.files[j] not in self.done:
                self.refresh_file_list()
                self.load_file(j)
                return
        self.refresh_file_list()
        self.set_status("All files done!")
        self.notify("All files processed.", title="Done")

    @on(Button.Pressed, "#apply")
    def _btn_apply(self) -> None: self.action_apply()

    @on(Button.Pressed, "#skip")
    def _btn_skip(self) -> None: self.action_skip()


def collect(target: Path, recursive: bool) -> list[Path]:
    if target.is_file(): return [target]
    it = target.rglob("*") if recursive else target.glob("*")
    return sorted(p for p in it if p.is_file() and p.suffix.lower() == ".mp3")

def main() -> None:
    ap = argparse.ArgumentParser(description="TUI MP3 renamer + ID3 tagger")
    ap.add_argument("path", nargs="?", default=".", help="folder or .mp3 file")
    ap.add_argument("-r", "--recursive", action="store_true")
    args = ap.parse_args()
    files = collect(Path(args.path).expanduser(), args.recursive)
    if not files: sys.exit("No .mp3 files found.")
    Mp3Tagger(files).run()


if __name__ == "__main__":
    main()
