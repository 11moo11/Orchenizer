"""Holding cell -> proposal -> (user review) -> library."""
import hashlib
import logging
import re
import shutil
import threading
from pathlib import Path

from . import artists, genres as genre_mod, tags
from .config import Config
from .musicbrainz import MusicBrainz
from .store import Store

log = logging.getLogger("orchenizer")
DISC_RE = re.compile(r"^(cd|disc|disk)\s*\d+$", re.I)
COVER_NAMES = ("cover", "folder", "front", "albumart")
IMG_EXT = (".jpg", ".jpeg", ".png")


def album_id(rel: str) -> str:
    return hashlib.sha1(rel.encode()).hexdigest()[:12]


def discover(holding: Path) -> dict[str, list[Path]]:
    """Map album root dir -> its audio files. Multi-disc subfolders roll up to the parent."""
    found: dict[Path, list[Path]] = {}
    for p in sorted(holding.rglob("*")):
        if p.is_file() and p.suffix.lower() in tags.AUDIO_EXT and not p.name.startswith("."):
            root = p.parent
            if DISC_RE.match(root.name) and root.parent != holding:
                root = root.parent
            if root != holding:  # loose files directly in the holding cell are skipped
                found.setdefault(root, []).append(p)
    return {str(k): v for k, v in found.items()}


def signature(files: list[Path]) -> str:
    h = hashlib.sha1()
    for f in sorted(files):
        st = f.stat()
        h.update(f"{f.name}{st.st_size}{int(st.st_mtime)}".encode())
    return h.hexdigest()


def find_cover(root: Path) -> Path | None:
    for p in sorted(root.iterdir()):
        if p.is_file() and p.suffix.lower() in IMG_EXT and p.stem.lower() in COVER_NAMES:
            return p
    return None


class Pipeline:
    def __init__(self, cfg: Config, store: Store, mb: MusicBrainz, default_genres: Path):
        self.cfg, self.store, self.mb, self.default_genres = cfg, store, mb, default_genres
        self.busy = threading.Lock()
        self.status = "idle"

    # ---- stage 1: scan + process ------------------------------------------------
    def scan(self) -> None:
        if not self.busy.acquire(blocking=False):
            return
        try:
            self.cfg.holding_dir.mkdir(parents=True, exist_ok=True)
            albums = discover(self.cfg.holding_dir)
            live = {album_id(str(Path(r).relative_to(self.cfg.holding_dir))) for r in albums}
            for aid, rec in self.store.all().items():  # forget albums that vanished
                if aid not in live and rec["status"] != "moved":
                    self.store.delete(aid)
            for root, files in albums.items():
                rel = str(Path(root).relative_to(self.cfg.holding_dir))
                aid, sig = album_id(rel), signature(files)
                rec = self.store.get(aid)
                if rec and rec.get("sig") == sig and rec["status"] in ("review", "skipped", "error"):
                    continue
                self.status = f"processing {rel}"
                self._process(aid, rel, Path(root), files, sig)
        finally:
            self.status = "idle"
            self.busy.release()

    def reprocess(self, aid: str) -> None:
        rec = self.store.get(aid)
        if rec:
            self.store.delete(aid)
        self.scan()

    def _process(self, aid, rel, root: Path, files, sig):
        rec = {"id": aid, "rel": rel, "sig": sig, "status": "error", "notes": []}
        try:
            t = tags.read_album(files)
            notes = rec["notes"]
            if t.unreadable:
                notes.append(f"{t.unreadable} file(s) had unreadable tags")
            artist, album = t.artist or "Unknown Artist", t.album or root.name

            mb_rel, mb_genres = None, []
            try:
                mb_rel = self.mb.find_release(artist, album, len(files))
                if mb_rel:
                    mb_genres = self.mb.genres(mb_rel)
                else:
                    notes.append("No confident MusicBrainz match")
            except Exception as e:
                notes.append(f"MusicBrainz lookup failed: {e}")

            cover = find_cover(root)
            cover_state = "existing file" if cover else None
            if not cover and any(tags.has_embedded_cover(f) for f in files):
                cover_state = "embedded"
            if not cover_state and mb_rel:
                got = self.mb.cover(mb_rel)
                if got:
                    data, mime = got
                    cover = root / ("cover.png" if mime == "image/png" else "cover.jpg")
                    cover.write_bytes(data)
                    cover_state = "downloaded"
            if not cover_state:
                notes.append("No cover art found")

            candidates = mb_genres or [(g, 1) for g in t.genres]
            rules = genre_mod.load_rules(self.cfg.genres_file, self.default_genres)
            new_genres = genre_mod.downsample(candidates, rules)

            use_artist = (mb_rel.artist if mb_rel and artist == "Unknown Artist" else artist)
            existing = artists.list_artists(self.cfg.music_dir, self.cfg.holding_dir)
            m = artists.find_match(use_artist, existing, self.cfg.threshold)
            rec.update(
                status="review",
                artist=use_artist, album=album, year=t.year or (mb_rel.year if mb_rel else ""),
                tracks=len(files), old_genres=t.genres, genres=new_genres,
                raw_genres=[g for g, _ in candidates],
                mb={"id": mb_rel.mbid, "score": mb_rel.score, "title": mb_rel.title} if mb_rel else None,
                cover=str(cover.relative_to(root)) if cover else None, cover_state=cover_state,
                dest_artist=m.folder or artists.sanitize(use_artist),
                dest_is_new=m.folder is None, match_score=m.score, candidates=m.candidates,
                folder_name=root.name,
            )
        except Exception as e:  # keep one bad album from blocking the queue
            log.exception("processing %s failed", rel)
            rec["notes"].append(f"Processing failed: {e}")
        self.store.put(aid, rec)

    # ---- stage 2: approval -> library ---------------------------------------------
    def approve(self, aid: str, artist_folder: str, folder_name: str, genre_text: str) -> str:
        rec = self.store.get(aid)
        if not rec or rec["status"] != "review":
            raise ValueError("Album is not awaiting review")
        root = self.cfg.holding_dir / rec["rel"]
        files = [Path(p) for p in discover_files(root)]
        genres = [g.strip() for g in genre_text.split(";") if g.strip()]

        existing = artists.list_artists(self.cfg.music_dir, self.cfg.holding_dir)
        artist_dir = artists.resolve_exact(artist_folder, existing) or artists.sanitize(artist_folder)
        dest = self.cfg.music_dir / artist_dir / artists.sanitize(folder_name)
        if dest.exists():
            raise ValueError(f"Destination already exists: {dest.relative_to(self.cfg.music_dir)}")

        if genres:
            tags.write_genres(files, genres)
        if self.cfg.embed_covers and rec.get("cover"):
            img = root / rec["cover"]
            mime = "image/png" if img.suffix.lower() == ".png" else "image/jpeg"
            for f in files:
                try:
                    tags.embed_cover(f, img.read_bytes(), mime)
                except Exception as e:
                    log.warning("could not embed cover in %s: %s", f, e)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(root), str(dest))
        self._prune_empty(root.parent)
        rec.update(status="moved", dest=str(dest.relative_to(self.cfg.music_dir)))
        self.store.put(aid, rec)
        return rec["dest"]

    def skip(self, aid: str) -> None:
        rec = self.store.get(aid)
        if rec:
            rec["status"] = "skipped"
            self.store.put(aid, rec)

    def _prune_empty(self, d: Path) -> None:
        while d != self.cfg.holding_dir and d.is_dir() and not any(d.iterdir()):
            d.rmdir()
            d = d.parent


def discover_files(root: Path) -> list[str]:
    return [str(p) for p in sorted(root.rglob("*")) if p.is_file() and p.suffix.lower() in tags.AUDIO_EXT]
