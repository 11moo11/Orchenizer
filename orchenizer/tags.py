"""Reading and writing audio tags (format-agnostic via mutagen)."""
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import mutagen
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3
from mutagen.mp4 import MP4, MP4Cover

AUDIO_EXT = {".mp3", ".flac", ".m4a", ".mp4", ".ogg", ".oga", ".opus"}


@dataclass
class AlbumTags:
    artist: str = ""
    album: str = ""
    year: str = ""
    genres: list[str] = field(default_factory=list)
    tracks: int = 0
    unreadable: int = 0


def _first(tags, key) -> str:
    v = tags.get(key) if tags else None
    return str(v[0]).strip() if v else ""


def read_album(files: list[Path]) -> AlbumTags:
    artists, albumartists, albums, years, genres = Counter(), Counter(), Counter(), Counter(), Counter()
    out = AlbumTags(tracks=len(files))
    for f in files:
        try:
            a = mutagen.File(f, easy=True)
        except Exception:
            a = None
        if a is None:
            out.unreadable += 1
            continue
        t = a.tags
        for key, ctr in (("artist", artists), ("albumartist", albumartists), ("album", albums)):
            if v := _first(t, key):
                ctr[v] += 1
        if v := _first(t, "date"):
            years[v[:4]] += 1
        for g in (t.get("genre") if t else None) or []:
            genres[str(g)] += 1
    n = max(len(files) - out.unreadable, 1)
    if albumartists:
        out.artist = albumartists.most_common(1)[0][0]
    elif artists:
        name, count = artists.most_common(1)[0]
        out.artist = name if count / n > 0.6 else "Various Artists"
    out.album = albums.most_common(1)[0][0] if albums else ""
    out.year = years.most_common(1)[0][0] if years else ""
    out.genres = [g for g, _ in genres.most_common()]
    return out


def quick(f: Path) -> tuple[str, str, int]:
    """(album, albumartist, disc number) for one file; blanks/0 when unknown."""
    try:
        a = mutagen.File(f, easy=True)
    except Exception:
        a = None
    t = a.tags if a else None
    disc = _first(t, "discnumber").split("/")[0].strip()
    return _first(t, "album"), _first(t, "albumartist"), int(disc) if disc.isdigit() else 0


def has_embedded_cover(f: Path) -> bool:
    try:
        a = mutagen.File(f)
        if a is None:
            return False
        if isinstance(a, FLAC):
            return bool(a.pictures)
        if isinstance(a, MP4):
            return bool(a.tags and a.tags.get("covr"))
        if a.tags is not None and hasattr(a.tags, "keys"):
            return any(k.startswith("APIC") or k == "metadata_block_picture" for k in a.tags.keys())
    except Exception:
        pass
    return False


def write_genres(files: list[Path], genres: list[str]) -> None:
    for f in files:
        a = mutagen.File(f, easy=True)
        if a is None:
            continue
        if a.tags is None:
            a.add_tags()
        a["genre"] = genres
        a.save()


def embed_cover(f: Path, image: bytes, mime: str) -> bool:
    ext = f.suffix.lower()
    if ext == ".mp3":
        try:
            t = ID3(f)
        except mutagen.id3.ID3NoHeaderError:
            t = ID3()
        t.delall("APIC")
        t.add(APIC(encoding=3, mime=mime, type=3, desc="Cover", data=image))
        t.save(f)
    elif ext == ".flac":
        a = FLAC(f)
        pic = Picture()
        pic.type, pic.mime, pic.data = 3, mime, image
        a.clear_pictures()
        a.add_picture(pic)
        a.save()
    elif ext in (".m4a", ".mp4"):
        a = MP4(f)
        fmt = MP4Cover.FORMAT_PNG if mime == "image/png" else MP4Cover.FORMAT_JPEG
        a["covr"] = [MP4Cover(image, imageformat=fmt)]
        a.save()
    else:
        return False
    return True


def extract_cover(files: list[Path]) -> tuple[bytes, str] | None:
    """Return the first embedded picture found in these files, as (bytes, mime)."""
    import base64
    for f in files:
        try:
            a = mutagen.File(f)
            data = None
            if isinstance(a, FLAC) and a.pictures:
                data = a.pictures[0].data
            elif isinstance(a, MP4) and a.tags and a.tags.get("covr"):
                data = bytes(a.tags["covr"][0])
            elif a is not None and a.tags is not None and hasattr(a.tags, "keys"):
                for k in a.tags.keys():
                    if k.startswith("APIC"):
                        data = a.tags[k].data
                        break
                    if k == "metadata_block_picture":
                        data = Picture(base64.b64decode(a.tags[k][0])).data
                        break
            if data:
                return data, "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
        except Exception:
            continue
    return None
