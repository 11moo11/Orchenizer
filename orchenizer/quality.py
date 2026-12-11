"""Is an album all there, and is one copy of it better than another?"""
from pathlib import Path

import mutagen

from . import tags

LOSSLESS = {"FLAC", "WavPack", "MonkeysAudio", "AIFF", "WAVE", "OptimFROG", "OggFLAC"}
MARGIN_KBPS = 16          # lossy copies must beat the old one by this much to count as "higher quality"


def _num(text: str) -> int:
    head = (text or "").split("/")[0].strip()
    return int(head) if head.isdigit() else 0


def _tag(a, key: str) -> str:
    try:
        v = a.tags.get(key) if a is not None and a.tags is not None else None
    except Exception:
        v = None
    return str(v[0]) if v else ""


def completeness(files: list[Path]) -> tuple[bool, str]:
    """Reads the track numbers first. An album is complete when each disc holds as many files as its last track number.
    Albums whose files carry no track numbers at all can't be judged and are let through."""
    discs: dict = {}                       # disc key -> [track numbers (0 = none)]
    for f in files:
        try:
            a = mutagen.File(f, easy=True)
        except Exception:
            a = None
        disc = _num(_tag(a, "discnumber"))
        discs.setdefault(disc or f.parent, []).append(_num(_tag(a, "tracknumber")))
    problems, multi = [], len(discs) > 1
    for n, (key, nums) in enumerate(sorted(discs.items(), key=lambda kv: str(kv[0])), 1):
        numbered = [x for x in nums if x]
        if not numbered:
            continue
        last, have = max(numbered), len(nums)
        if have == last and len(set(numbered)) == have:
            continue
        label = f"disc {key if isinstance(key, int) else n}: " if multi else ""
        missing = sorted(set(range(1, last + 1)) - set(numbered))
        if have < last:
            shown = ", ".join(map(str, missing[:8])) + (" ..." if len(missing) > 8 else "")
            problems.append(f"{label}{have} of {last} tracks are here" + (f" (missing {shown})" if missing else ""))
        else:
            problems.append(f"{label}{have} files but the last track is {last} (duplicate or unnumbered files?)")
    if not problems:
        return True, ""
    return False, "Waiting for the rest of the album: " + "; ".join(problems) + ". It is processed once every track has arrived."


def audio_quality(files: list[Path]) -> dict:
    """Track count and a comparable quality figure for a set of audio files."""
    infos = []
    for f in files:
        try:
            a = mutagen.File(f)
            i = a.info if a is not None else None
            if i is None:
                continue
            lossless = type(a).__name__ in LOSSLESS or getattr(i, "codec", "") == "alac"
            infos.append((f.suffix.lower().lstrip("."), lossless, getattr(i, "bits_per_sample", 0) or 16,
                          getattr(i, "sample_rate", 0) or 44100, (getattr(i, "bitrate", 0) or 0) / 1000))
        except Exception:
            continue
    if not infos:
        return {"count": len(files), "lossless": False, "kbps": 0, "depth": 0, "rate": 0, "label": f"{len(files)} files"}
    lossless = all(i[1] for i in infos)
    fmt = max({i[0] for i in infos}, key=[i[0] for i in infos].count).upper()
    kbps = sum(i[4] for i in infos) / len(infos)
    depth, rate = max(i[2] for i in infos), max(i[3] for i in infos)
    detail = f"{depth}-bit/{rate / 1000:g} kHz" if lossless else f"~{round(kbps)} kbps"
    return {"count": len(files), "lossless": lossless, "kbps": kbps, "depth": depth, "rate": rate,
            "label": f"{len(files)} track{'' if len(files) == 1 else 's'} · {fmt} {detail}"}


def compare(incoming: list[Path], existing: list[Path]) -> dict:
    """Is the incoming copy an upgrade? It must hold MORE tracks AND be of HIGHER quality."""
    new, old = audio_quality(incoming), audio_quality(existing)
    if not existing:
        higher = True
    elif new["lossless"] != old["lossless"]:
        higher = new["lossless"]
    elif new["lossless"]:
        higher = new["depth"] * new["rate"] > old["depth"] * old["rate"]
    else:
        higher = new["kbps"] >= old["kbps"] + MARGIN_KBPS
    more = new["count"] > old["count"]
    return {"upgrade": bool(more and higher), "more": more, "higher": higher, "incoming": new["label"],
            "existing": old["label"] if existing else "no audio files"}
