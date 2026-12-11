"""Minimal MusicBrainz + Cover Art Archive client (rate limited to 1 req/s)."""
import re
import threading
import time
from dataclasses import dataclass, field

import requests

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
        found = self._find(artist, album, tracks)
        cleaned = clean_title(album)
        if not found and cleaned != album:  # "Title (Remastered)" -> "Title"
            found = self._find(artist, cleaned, tracks)
        return found

    def _find(self, artist: str, album: str, tracks: int = 0) -> MBRelease | None:
        q = f'release:"{_esc(album)}"'
        if artist and artist != "Various Artists":
            q += f' AND artist:"{_esc(artist)}"'
        data = self._json("release", query=q, limit=10)
        best = None
        for r in data.get("releases", []):
            score = int(r.get("score", 0))
            if score < 85:
                continue
            count = sum(m.get("track-count", 0) for m in r.get("media", []))
            # Prefer releases whose track count matches what we have on disk.
            rank = (score + (10 if tracks and count == tracks else 0), r.get("status") == "Official")
            if best is None or rank > best[0]:
                best = (rank, r, score)
        if not best:
            return None
        r = best[1]
        credit = r.get("artist-credit") or [{}]
        return MBRelease(
            mbid=r["id"],
            rgid=(r.get("release-group") or {}).get("id"),
            artist="".join(c.get("name", "") + c.get("joinphrase", "") for c in credit),
            title=r.get("title", album),
            year=(r.get("date") or "")[:4],
            score=best[2],
        )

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
