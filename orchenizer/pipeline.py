"""Green Room -> proposal -> (user review) -> library."""
import hashlib
import logging
import re
import shutil
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import artists, genres as genre_mod, quality, tags
from .config import Config
from .musicbrainz import MusicBrainz, parse_release_ref
from .store import Store

log = logging.getLogger("orchenizer")
DISC_RE = re.compile(r"^(cd|disc|disk)\s*\d+$", re.I)
COVER_NAMES = ("cover", "folder", "front", "albumart")
IMG_EXT = (".jpg", ".jpeg", ".png")
RETRY_AFTER = 600  # seconds before an album whose MusicBrainz lookup failed is tried again


DISC_SUFFIX_RE = re.compile(r"\s*[\(\[]?\s*(cd|disc|disk)\s*\d+\s*[\)\]]?\s*$", re.I)


@dataclass
class Group:
    rel: str                 # unique key, also what is shown in the UI
    files: list[Path]
    root: Path | None        # the album's own folder, or None for loose files
    album: str = ""          # grouping key for loose files
    albumartist: str = ""


def mutagen_artist(f: Path) -> str:
    try:
        import mutagen
        t = mutagen.File(f, easy=True).tags
        return str((t.get("albumartist") or t.get("artist") or [""])[0])
    except Exception:
        return ""


def album_id(rel: str) -> str:
    return hashlib.sha1(rel.encode()).hexdigest()[:12]


def discover(holding: Path) -> list[Group]:
    """Find albums in the Green Room.

    A folder holding one album is moved as-is (multi-disc subfolders roll up to the parent).
    Loose files, and folders mixing several albums, are grouped by their album tag instead.
    """
    by_dir: dict[Path, list[Path]] = {}
    for p in sorted(holding.rglob("*")):
        if p.is_file() and p.suffix.lower() in tags.AUDIO_EXT and not p.name.startswith("."):
            root = p.parent
            if DISC_RE.match(root.name) and root.parent != holding:
                root = root.parent
            by_dir.setdefault(root, []).append(p)

    groups: list[Group] = []
    for root, files in by_dir.items():
        loose = root == holding
        split: dict[tuple[str, str], list[Path]] = {}
        for f in files:
            album, aa, _ = tags.quick(f)
            album = DISC_SUFFIX_RE.sub("", album).strip()
            split.setdefault((album, aa), []).append(f)
        albums = {k[0] for k in split if k[0]}
        if not loose and len(albums) <= 1:
            groups.append(Group(str(root.relative_to(holding)), files, root))
            continue
        where = "" if loose else f"{root.relative_to(holding)}/"
        for (album, aa), fs in split.items():
            name = album or "Unknown Album"
            groups.append(Group(f"{where}[loose] {aa + ' - ' if aa else ''}{name}", fs, None, name, aa))
    return groups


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
    def __init__(self, cfg: Config, store: Store, mb: MusicBrainz, scripts, auto_lookup=None, yolo=None):
        self.cfg, self.store, self.mb, self.scripts = cfg, store, mb, scripts
        self.auto_lookup = auto_lookup or (lambda: True)   # look up newly seen albums on MusicBrainz?
        self.yolo = yolo or (lambda: {"on": False})                 # YOLO mode: file confident matches without asking
        self.populate_only = False                         # next pass: read tags only (after changing the folder)
        self.busy = threading.Lock()
        self.status = "idle"
        self.last_fp: str | None = None
        self.job: dict | None = None            # progress of the pass running right now
        self.last_job = {"id": 0, "label": "", "count": 0, "ids": [], "filed": 0}
        self.next_label: str | None = None
        self._seq = 0
        self._again = False
        self._dest_cache: dict = {}
        for aid, rec in store.all().items():  # the Skip button is gone; put old skipped albums back in review
            if rec["status"] == "skipped":
                rec["status"] = "review"
                store.put(aid, rec)

    # ---- change detection ---------------------------------------------------------
    def fingerprint(self) -> tuple[str, float]:
        """Cheap hash of audio file names/sizes/mtimes (no tag reading), and the newest mtime."""
        h, newest = hashlib.sha1(), 0.0
        for dirpath, _, names in os.walk(self.cfg.holding_dir):
            for n in sorted(names):
                if n.lower().endswith(tuple(tags.AUDIO_EXT)) and not n.startswith("."):
                    st = os.stat(os.path.join(dirpath, n))
                    h.update(f"{dirpath}/{n}{st.st_size}{st.st_mtime_ns}".encode())
                    newest = max(newest, st.st_mtime)
        return h.hexdigest(), newest

    @staticmethod
    def _due(rec: dict) -> bool:
        return bool(rec.get("mb_failed")) and time.time() - rec["mb_failed"] > RETRY_AFTER

    def _retry_due(self) -> bool:
        return any(self._due(r) for r in self.store.all().values() if r["status"] == "review")

    def check(self, force: bool = False) -> bool:
        """Run a full scan only if something changed and has stopped changing."""
        if not self.cfg.holding_dir.is_dir():
            self.cfg.holding_dir.mkdir(parents=True, exist_ok=True)
        fp, newest = self.fingerprint()
        if not force and self._retry_due():
            force = True
        if not force:
            if fp == self.last_fp:
                return False
            if time.time() - newest < self.cfg.settle:  # still being written/downloaded
                return False
        if self.scan():
            self.last_fp = fp
            return True
        return False

    # ---- stage 1: scan + process ------------------------------------------------
    def scan(self) -> bool:
        if not self.busy.acquire(blocking=False):
            self._again = True   # a pass is already running: do another one as soon as it ends
            return False
        try:
            while True:
                self._again = False
                self._pass()
                if not self._again:
                    return True
        finally:
            self.status = "idle"
            self.busy.release()

    def _pass(self) -> None:
        self.cfg.holding_dir.mkdir(parents=True, exist_ok=True)
        groups = discover(self.cfg.holding_dir)
        live = {album_id(g.rel) for g in groups}
        for aid, rec in self.store.all().items():  # forget albums that vanished
            if aid not in live and rec["status"] != "moved":
                self.store.delete(aid)
        lookup_pass = self.auto_lookup() and not self.populate_only
        self.populate_only = False
        todo = []
        for g in groups:
            aid, sig = album_id(g.rel), signature(g.files)
            rec = self.store.get(aid)
            if rec and rec.get("sig") == sig and rec["status"] in ("review", "error", "waiting") \
                    and not self._due(rec) and not rec.get("reprocess") and not self._stale_clash(rec):
                continue
            if rec and rec.get("force_lookup"):
                lookup = True                               # the user asked for MusicBrainz explicitly
            elif rec and rec.get("reprocess"):
                lookup = rec.get("mb_state") != "skipped"   # reprocessing keeps the album's mode
            else:
                lookup = lookup_pass
            todo.append((aid, sig, g, lookup))
        if not todo:
            return
        self._seq += 1
        label = self.next_label or ("Processing" if any(t[3] for t in todo) else "Reading albums")
        self.next_label = None
        self.job = {"id": self._seq, "label": label, "done": 0, "total": len(todo), "current": ""}
        filed = 0
        try:
            for aid, sig, g, lookup in todo:
                self.job["current"] = self.status = g.rel
                self._process(aid, g, sig, lookup)
                if lookup and self._auto_file(aid):
                    filed += 1
                self.job["done"] += 1
        finally:
            self.last_job = {"id": self._seq, "label": label, "count": self.job["done"],
                             "ids": [t[0] for t in todo], "filed": filed}
            self.job = None

    def _process(self, aid: str, g: Group, sig: str, lookup: bool = True):
        rel, files, root = g.rel, g.files, g.root
        loose = root is None
        rec = {"id": aid, "rel": rel, "sig": sig, "status": "error", "notes": [], "loose": loose}
        try:
            done, why = quality.completeness(files)    # track numbers first: is the whole album here yet?
            if not done:                                # ...or does it complete a part that was already filed?
                done, why = quality.completeness(files, self._filed_part(g))
            if not done:
                rec.update(status="waiting", notes=[why], tracks=len(files), mb_state="skipped",
                           files=[str(f.relative_to(self.cfg.holding_dir)) for f in files])
                self.store.put(aid, rec)
                return
            t = tags.read_album(files)
            notes = rec["notes"]
            if why:
                notes.append(why)
            if t.unreadable:
                notes.append(f"{t.unreadable} file(s) had unreadable tags")
            artist = t.artist or "Unknown Artist"
            album = g.album or t.album or (root.name if root else "Unknown Album")
            if loose and album == "Unknown Album":
                notes.append("Loose files with no album tag - rename the folder below")

            mb_rel, mb_genres = None, []
            rec["mb_state"] = "skipped" if not lookup else "done"
            try:
                override = (self.store.get(aid) or {}).get("mb_override")
                if override:
                    rec["mb_override"] = override
                if lookup and override:    # the user named the release themselves
                    mb_rel = self.mb.get_release(override)
                    mb_genres = self.mb.genres(mb_rel)
                elif lookup:   # "populate only" passes never contact MusicBrainz
                    mb_rel = self.mb.find_release(artist, album, len(files))
                if lookup and not override:
                    if mb_rel:
                        mb_genres = self.mb.genres(mb_rel)
                    else:
                        tr = getattr(self.mb, "last_trace", None) or []
                        notes.append(f"No confident MusicBrainz match for “{album}” by “{artist}”"
                                     + (" - " + "; ".join(tr[-2:]) if tr else "")
                                     + ". If the tags or folder name differ from the MusicBrainz title, fix them and rescan.")
            except Exception as e:
                rec["mb_failed"] = time.time()
                notes.append(f"MusicBrainz lookup failed ({e}). Will retry automatically in "
                             f"{RETRY_AFTER // 60} minutes - or press Reprocess.")

            # Where cover art lives: inside the album folder, or - for loose files - next to
            # them only if they are alone there; downloads for loose albums go to the config dir.
            src_dir = root or files[0].parent
            sole = loose and all(f.parent == src_dir for f in files) and \
                len(files) == sum(1 for x in src_dir.iterdir() if x.suffix.lower() in tags.AUDIO_EXT)
            cover = find_cover(root) if root else (find_cover(src_dir) if sole else None)
            cover_state = "existing file" if cover else None
            if not cover and any(tags.has_embedded_cover(f) for f in files):
                cover_state = "embedded"
            if not cover_state and mb_rel and lookup and not rec.get("mb_failed"):
                got = self.mb.cover(mb_rel)
                if got:
                    data, mime = got
                    ext = "png" if mime == "image/png" else "jpg"
                    if root:
                        cover = root / f"cover.{ext}"
                    else:
                        (self.cfg.config_dir / "covers").mkdir(parents=True, exist_ok=True)
                        cover = self.cfg.config_dir / "covers" / f"{aid}.{ext}"
                    cover.write_bytes(data)
                    cover_state = "downloaded"
            if not cover_state and lookup:
                notes.append("No cover art found: " + ("MusicBrainz has no confident match to take one from" if not mb_rel else
                             f"the MusicBrainz release has no front cover on the Cover Art Archive (https://musicbrainz.org/release/{mb_rel.mbid})"))

            candidates = mb_genres or [(g_, 1) for g_ in t.genres]

            use_artist = (mb_rel.artist if mb_rel and artist == "Unknown Artist" else artist)
            existing = artists.list_artists(self.cfg.music_dir, self.cfg.holding_dir)
            m = artists.find_match(use_artist, existing, self.cfg.threshold)
            rec.update(
                status="review",
                artist=use_artist, album=album, year=t.year or (mb_rel.year if mb_rel else ""),
                tracks=len(files), old_genres=t.genres, genres=[],
                raw_genres=[x for x, _ in candidates],
                mb={"id": mb_rel.mbid, "score": mb_rel.score, "title": mb_rel.title} if mb_rel else None,
                cover=cover.name if cover else None, cover_abs=str(cover) if cover else None,
                cover_state=cover_state,
                dest_artist=m.folder or artists.sanitize(use_artist),
                dest_is_new=m.folder is None, match_score=m.score, candidates=m.candidates,
                folder_name=artists.sanitize(album) if loose else root.name,
                files=[str(f.relative_to(self.cfg.holding_dir)) for f in files],
                genre_candidates=[[n, w] for n, w in candidates],
            )
            rec["genres"] = genre_mod.core_default(candidates)
            self.scripts.run("on_process", rec)   # user scripts (incl. the genre downsampler)
            rec["genres"] = [str(x) for x in rec.get("genres") or []]
        except Exception as e:  # keep one bad album from blocking the queue
            log.exception("processing %s failed", rel)
            rec["notes"].append(f"Processing failed: {e}")
        self.store.put(aid, rec)

    # ---- YOLO mode ------------------------------------------------------------------
    def yolo_blockers(self, rec: dict, opt: dict) -> list[str]:
        """Why an album may NOT be filed on its own (empty list = confident enough)."""
        why = []
        if rec.get("status") != "review":
            return ["not in review"]
        if rec.get("mb_state") != "done" or rec.get("mb_failed"):
            why.append("not looked up on MusicBrainz")
        elif not rec.get("mb"):
            why.append("no MusicBrainz match")
        elif rec["mb"]["score"] < opt.get("confidence", 95):
            why.append(f"MusicBrainz match only {rec['mb']['score']}%")
        if rec.get("artist") in (None, "", "Unknown Artist"):
            why.append("unknown artist")
        if rec.get("dest_is_new") and not opt.get("new_artists", True):
            why.append("new artist folder")
        for n in rec.get("notes", []):
            if not n.startswith(("No cover art found", "Auto-file skipped", "Held back", "Completes an album already")):
                why.append(n)
        return why

    def _auto_file(self, aid: str) -> bool:
        opt = self.yolo()
        if not opt.get("on"):
            return False
        rec = self.store.get(aid)
        if not rec:
            return False
        why = self.yolo_blockers(rec, opt)
        if why:
            own = [r for r in why if r not in rec.get("notes", [])]     # reasons the card doesn't already show
            if own and rec.get("mb_state") == "done":
                rec["notes"].append("Held back from auto-filing: " + "; ".join(own))
                self.store.put(aid, rec)
            return False
        try:
            self.approve(aid, rec["dest_artist"], rec["folder_name"], "; ".join(rec.get("genres") or []))
        except Exception as e:                     # leave it for a human, and say why
            log.warning("YOLO could not file %s: %s", rec["rel"], e)
            rec = self.store.get(aid) or rec
            rec.setdefault("notes", []).append(f"Auto-file skipped: {e}")
            self.store.put(aid, rec)
            return False
        rec = self.store.get(aid)
        rec["auto"] = True
        self.store.put(aid, rec)
        return True

    # ---- stage 2: approval -> library ---------------------------------------------
    def approve(self, aid: str, artist_folder: str, folder_name: str, genre_text: str) -> str:
        rec = self.store.get(aid)
        if not rec or rec["status"] != "review":
            raise ValueError("Album is not awaiting review")
        holding = self.cfg.holding_dir
        loose = rec.get("loose", False)
        files = [holding / f for f in rec["files"]] if loose else \
            [Path(p) for p in discover_files(holding / rec["rel"])]
        missing = [f.name for f in files if not f.exists()]
        if missing:
            raise ValueError(f"Files changed since processing ({missing[0]}...) - reprocess it")
        genres = [g.strip() for g in genre_text.split(";") if g.strip()]

        existing = artists.list_artists(self.cfg.music_dir, self.cfg.holding_dir)
        artist_dir = artists.resolve_exact(artist_folder, existing) or artists.sanitize(artist_folder)
        dest = self.cfg.music_dir / artist_dir / artists.sanitize(folder_name)
        replaced, merging = None, False
        if dest.exists():
            cmp = quality.compare(files, [Path(p) for p in discover_files(dest)] if dest.is_dir() else [])
            merging = cmp["merge"]
            if not merging and not cmp["upgrade"]:
                raise ValueError(f"Destination already exists: {dest.relative_to(self.cfg.music_dir)} "
                                 f"(yours: {cmp['incoming']}; there: {cmp['existing']} - only a copy with more tracks AND higher quality replaces it)")
            replaced = not merging     # an upgrade sets the old copy aside just before the new one moves in; a merge adds to it

        targets = {}
        if merging and not loose:
            root0 = holding / rec["rel"]
            targets = {f: dest / f.relative_to(root0) for f in files}
        if loose:  # multi-disc loose files go into "Disc N" subfolders
            discs = {f: tags.quick(f)[2] for f in files}
            multi = max(discs.values(), default=0) > 1
            for f in files:
                sub = f"Disc {discs[f] or 1}" if multi else ""
                targets[f] = dest / sub / f.name
            if len(set(targets.values())) != len(targets):
                raise ValueError("Two files would have the same name in the album folder")

        if genres:
            tags.write_genres(files, genres)
        cover = Path(rec["cover_abs"]) if rec.get("cover_abs") else None
        preview = bool(rec.get("cover_preview"))  # picture extracted from the files just for display
        if self.cfg.embed_covers and cover and cover.exists() and not preview:
            mime = "image/png" if cover.suffix.lower() == ".png" else "image/jpeg"
            for f in files:
                try:
                    tags.embed_cover(f, cover.read_bytes(), mime)
                except Exception as e:
                    log.warning("could not embed cover in %s: %s", f, e)

        if replaced:
            replaced = self._set_aside(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if merging:
            if any(t.exists() for t in targets.values()):
                raise ValueError("A file with the same name is already in the album folder")
        if loose or merging:
            sources = {f.parent for f in files}
            for f, t in targets.items():
                t.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(f), str(t))
            if cover and cover.exists():
                if not preview and not (dest / f"cover{cover.suffix.lower()}").exists():
                    shutil.copy(cover, dest / f"cover{cover.suffix.lower()}")
                in_holding = self.cfg.holding_dir in cover.parents
                if not in_holding or not any(p.suffix.lower() in tags.AUDIO_EXT for p in cover.parent.iterdir()):
                    cover.unlink()  # our cached copy, or a cover whose album has left
            for d in sources:
                self._prune_empty(d)
        else:
            root = holding / rec["rel"]
            shutil.move(str(root), str(dest))
            self._prune_empty(root.parent)
            if preview and cover and cover.exists():
                cover.unlink()
        rec.update(status="moved", dest=str(dest.relative_to(self.cfg.music_dir)))
        if replaced:
            rec["replaced"] = replaced
        self.store.put(aid, rec)
        self.scripts.run("on_filed", dict(rec))
        return rec["dest"]

    def _stale_clash(self, rec: dict) -> bool:
        """An 'already exists' failure recorded earlier that no longer applies (the rest of the album can now be merged in)."""
        if rec["status"] != "review" or not any(n.startswith("Auto-file skipped: Destination already exists") for n in rec.get("notes", [])):
            return False
        try:
            c = self.check_dest(rec, self.cfg.music_dir / artists.sanitize(rec["dest_artist"]) / artists.sanitize(rec["folder_name"]))
        except Exception:
            return False
        return bool(c.get("merge") or c.get("upgrade"))

    def _filed_part(self, g: Group) -> list[Path]:
        """Audio already in the library under the folder this album would be filed to (an earlier part of the same album)."""
        try:
            m = tags.quick(g.files[0])
            a = mutagen_artist(g.files[0]) or m[1]
            album = g.album or m[0] or (g.root.name if g.root else "")
            folder = artists.sanitize(album) if g.root is None else g.root.name
            match = artists.find_match(a, artists.list_artists(self.cfg.music_dir, self.cfg.holding_dir), self.cfg.threshold)
            if not match.folder or not folder:
                return []
            dest = self.cfg.music_dir / match.folder / folder
            return [Path(p) for p in discover_files(dest)] if dest.is_dir() else []
        except Exception:
            return []

    def _set_aside(self, dest: Path) -> str:
        """Move an older copy out of the way (never deleted): <library>/_Replaced/<Artist>/<Album> (<date>)."""
        spot = self.cfg.music_dir / "_Replaced" / dest.parent.name / f"{dest.name} ({time.strftime('%Y-%m-%d %H%M%S')})"
        spot.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(dest), str(spot))
        return str(spot.relative_to(self.cfg.music_dir))

    def check_dest(self, rec: dict, dest: Path) -> dict:
        """Does filing here clash with an existing folder, and would this album be an upgrade over it?"""
        if not dest.exists():
            return {}
        key = (rec["id"], rec.get("sig"), str(dest), dest.stat().st_mtime_ns)
        hit = self._dest_cache.get(key)
        if hit is None:
            holding = self.cfg.holding_dir
            files = [holding / f for f in rec["files"]] if rec.get("loose") else [Path(p) for p in discover_files(holding / rec["rel"])]
            hit = quality.compare([f for f in files if f.exists()], [Path(p) for p in discover_files(dest)] if dest.is_dir() else [])
            self._dest_cache = {k: v for k, v in self._dest_cache.items() if k[0] != rec["id"]}
            self._dest_cache[key] = hit
        return hit

    def rerun_scripts(self) -> int:
        """Re-apply user scripts to albums already waiting for review (e.g. after editing genre rules)."""
        n = 0
        for rec in self.store.all().values():
            if rec["status"] == "review" and "genre_candidates" in rec:
                rec["genres"] = genre_mod.core_default([tuple(c) for c in rec["genre_candidates"]])
                self.scripts.run("on_process", rec)
                rec["genres"] = [str(x) for x in rec.get("genres") or []]
                self.store.put(rec["id"], rec)
                n += 1
        return n

    def use_release(self, aid: str, ref: str) -> None:
        """Take this album's MusicBrainz release from a link or ID the user pasted, then re-read it with that release."""
        mbid = parse_release_ref(ref)
        if not mbid:
            raise ValueError("That doesn't look like a MusicBrainz release link or ID (a release page, not a release group).")
        rec = self.store.get(aid)
        if not rec:
            raise ValueError("Album not found")
        rec["mb_override"] = mbid
        self.store.put(aid, rec)
        self.reprocess_many([aid], True)

    def reprocess_many(self, ids: list[str], lookup: bool = False) -> None:
        """Re-read these albums. lookup=True also asks MusicBrainz, whatever the auto-lookup setting."""
        for aid in ids:  # keep the card on screen; the fresh result replaces it
            rec = self.store.get(aid)
            if rec:
                rec["reprocess"] = True
                rec["force_lookup"] = lookup
                self.store.put(aid, rec)
        self.next_label = "Looking up on MusicBrainz" if lookup else "Reprocessing"
        self.check(force=True)

    def ensure_preview(self, aid: str) -> Path | None:
        """Cover image to show for an album; extracts embedded art to the cache when there is no file."""
        rec = self.store.get(aid)
        if not rec:
            return None
        if rec.get("cover_abs"):
            return Path(rec["cover_abs"])
        if rec.get("cover_state") != "embedded":
            return None
        got = tags.extract_cover([self.cfg.holding_dir / f for f in rec.get("files", [])])
        if not got:
            return None
        data, mime = got
        path = self.cfg.config_dir / "covers" / f"{aid}.{'png' if mime == 'image/png' else 'jpg'}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        rec.update(cover_abs=str(path), cover=path.name, cover_preview=True)
        self.store.put(aid, rec)
        return path

    def _prune_empty(self, d: Path) -> None:
        while d != self.cfg.holding_dir and d.is_dir() and not any(d.iterdir()):
            d.rmdir()
            d = d.parent


def discover_files(root: Path) -> list[str]:
    return [str(p) for p in sorted(root.rglob("*")) if p.is_file() and p.suffix.lower() in tags.AUDIO_EXT]
