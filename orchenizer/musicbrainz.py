"""Minimal MusicBrainz + Cover Art Archive client (rate limited to 1 req/s)."""
import re
import threading
import time
from dataclasses import dataclass, field

import requests
from rapidfuzz import fuzz

from . import __version__

MB = "https://musicbrainz.org/ws/2"
CAA = "https://coverartarchive.org"


@dataclass
class MBRelease:
    mbid: str
    rgid: str | None
    artist: str
    title: str
    year: str
    score: int
    genres: list[tuple[str, int]] = field(default_factory=list)


class MusicBrainz:
    def __init__(self, contact: str = "unset"):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = f"Orchenizer/{__version__} ( {contact} )"
        self._lock = threading.Lock()
        self._last = 0.0

    def _get(self, url: str, **kw):
        with self._lock:  # MusicBrainz allows ~1 request per second
            wait = 1.1 - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            try:
                return self.s.get(url, timeout=20, **kw)
            finally:
                self._last = time.monotonic()

    def _json(self, path: str, **params) -> dict:
        for attempt in range(5):  # 503 = busy or throttling us: honour Retry-After, else back off
            r = self._get(f"{MB}/{path}", params={"fmt": "json", **params})
            if r.status_code not in (429, 502, 503):
                break
            wait = r.headers.get("Retry-After", "")
            time.sleep(min(int(wait), 60) if wait.isdigit() else 3 * 2 ** attempt)
        r.raise_for_status()
        return r.json()

    def find_release(self, artist: str, album: str, tracks: int = 0) -> MBRelease | None:
        """Search in widening steps; self.last_trace says what was asked and why candidates were turned down."""
        self.last_trace = trace = []
        clean = clean_title(album)
        variants = []
        for t in (album, clean, plain_title(album), plain_title(clean)):
            if t and t not in variants:
                variants.append(t)
        for t in variants:
            found = self._find(artist, t, tracks, trace, album)
            if found:
                return found
        # last resort: unquoted words, which tolerates punctuation and word order differences
        return self._find(artist, plain_title(album), tracks, trace, album, loose=True)

    def _find(self, artist: str, album: str, tracks: int, trace: list, wanted: str, loose: bool = False) -> MBRelease | None:
        if loose:
            q = "release:(" + " ".join(_esc(w) for w in album.split()) + ")"
            if artist and artist != "Various Artists":
                q += " AND artist:(" + " ".join(_esc(w) for w in artist.split()) + ")"
        else:
            q = f'release:"{_esc(album)}"'
            if artist and artist != "Various Artists":
                q += f' AND artist:"{_esc(artist)}"'
        data = self._json("release", query=q, limit=15)
        rels = data.get("releases", [])
        best, closest = None, None
        for r in rels:
            lucene = int(r.get("score", 0))
            credit = r.get("artist-credit") or [{}]
            who = "".join(c.get("name", "") + c.get("joinphrase", "") for c in credit)
            t_sim = max(fuzz.ratio(plain_title(wanted).lower(), plain_title(r.get("title", "")).lower()),
                        fuzz.ratio(plain_title(album).lower(), plain_title(r.get("title", "")).lower()))
            a_sim = fuzz.ratio(plain_title(artist).lower(), plain_title(who).lower()) if artist and artist != "Various Artists" else 100
            fuzzy = round((t_sim * 2 + a_sim) / 3) if t_sim >= 88 and a_sim >= 80 else 0
            score = max(lucene, fuzzy) if lucene >= 85 or fuzzy else lucene
            if closest is None or score > closest[0]:
                closest = (score, r.get("title", "?"), who)
            if score < 85:
                continue
            count = sum(m.get("track-count", 0) for m in r.get("media", []))
            # Prefer releases whose track count matches what we have on disk.
            rank = (score + (10 if tracks and count == tracks else 0), r.get("status") == "Official")
            if best is None or rank > best[0]:
                best = (rank, r, score, who)
        step = "unquoted words" if loose else "exact title"
        if not best:
            if not rels:
                trace.append(f"{step} “{album}”: MusicBrainz returned nothing")
            else:
                trace.append(f"{step} “{album}”: {len(rels)} result(s), best “{closest[1]}” by {closest[2]} scored {closest[0]}% (needs 85%)")
            return None
        r = best[1]
        return MBRelease(
            mbid=r["id"],
            rgid=(r.get("release-group") or {}).get("id"),
            artist=best[3],
            title=r.get("title", album),
            year=(r.get("date") or "")[:4],
            score=best[2],
        )

    def get_release(self, mbid: str) -> MBRelease:
        """A release the user named by link or ID."""
        r = self._json(f"release/{mbid}", inc="artist-credits release-groups")
        credit = r.get("artist-credit") or [{}]
        return MBRelease(mbid=r["id"], rgid=(r.get("release-group") or {}).get("id"),
                         artist="".join(c.get("name", "") + c.get("joinphrase", "") for c in credit),
                         title=r.get("title", ""), year=(r.get("date") or "")[:4], score=100)

    def genres(self, rel: MBRelease) -> list[tuple[str, int]]:
        """Release-group genres, falling back to the release's, then the artist's."""
        found: dict[str, int] = {}
        try:
            if rel.rgid:
                for g in self._json(f"release-group/{rel.rgid}", inc="genres").get("genres", []):
                    found[g["name"]] = g.get("count", 1)
            if not found:
                for g in self._json(f"release/{rel.mbid}", inc="genres").get("genres", []):
                    found[g["name"]] = g.get("count", 1)
            if not found:
                data = self._json(f"release/{rel.mbid}", inc="artists")
                aid = ((data.get("artist-credit") or [{}])[0].get("artist") or {}).get("id")
                if aid:
                    for g in self._json(f"artist/{aid}", inc="genres").get("genres", []):
                        found[g["name"]] = g.get("count", 1)
        except requests.RequestException:
            pass
        return sorted(found.items(), key=lambda x: -x[1])

    def cover(self, rel: MBRelease) -> tuple[bytes, str] | None:
        urls = [f"{CAA}/release/{rel.mbid}/front-1200"]
        if rel.rgid:
            urls.append(f"{CAA}/release-group/{rel.rgid}/front-1200")
        for u in urls:
            try:
                r = self._get(u, allow_redirects=True)
            except requests.RequestException:
                continue
            if r.status_code == 200 and r.content:
                return r.content, r.headers.get("Content-Type", "image/jpeg").split(";")[0]
        return None


_MBID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def parse_release_ref(text: str) -> str | None:
    """A MusicBrainz release link or bare ID -> the release ID. Release-group links are refused (they name no single release)."""
    text = (text or "").strip()
    if "/release-group/" in text:
        return None
    m = _MBID.search(text)
    return m.group(0).lower() if m else None


def plain_title(t: str) -> str:
    """Titles as MusicBrainz tends to hold them: straight quotes, no trailing (year), no stray punctuation."""
    t = (t or "").replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    t = re.sub(r"\s*[\(\[](?:19|20)\d\d[\)\]]\s*$", "", t)
    t = re.sub(r"\s+[-\u2013\u2014:]\s+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


_EDITION = re.compile(r"\s*[\(\[][^)\]]*(remaster|deluxe|edition|expanded|anniversary|bonus|reissue|version)[^)\]]*[\)\]]\s*$", re.I)


def clean_title(title: str) -> str:
    """Drop trailing edition tags that MusicBrainz release titles usually don't carry."""
    out = title
    while True:
        new = _EDITION.sub("", out).strip()
        if new == out or not new:
            return out
        out = new
