"""Is an album all there, and is one copy of it better than another?"""
import re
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


NAME_RE = re.compile(r"^\s*\(?(?:(\d{1,2})[-.])?(\d{1,3})\)?(?=[\s._\-])")   # "01 - Song", "01. Song", "1-03 Song"


MID_RE = re.compile(r"\s[-\u2013]\s(\d{1,3})\s[-\u2013]\s")   # "Artist - Album - 03 - Song"


def _items(files: list[Path]) -> list[dict]:
    """Disc and track number of every file: from the tags, or - when the files carry none - from "01 - Song" style names."""
    items = []
    for f in files:
        try:
            a = mutagen.File(f, easy=True)
        except Exception:
            a = None
        m = NAME_RE.match(f.stem)
        mid = MID_RE.findall(f.stem)
        items.append({"f": f, "disc": _num(_tag(a, "discnumber")), "track": _num(_tag(a, "tracknumber")),
                      "ndisc": int(m.group(1)) if m and m.group(1) else 0, "ntrack": int(m.group(2)) if m else (int(mid[-1]) if mid else 0)})
    if not any(i["track"] for i in items) and sum(1 for i in items if i["ntrack"]) >= 0.8 * len(items):
        for i in items:                      # tags carry no numbers but the names do
            i["track"], i["disc"] = i["ntrack"], i["disc"] or i["ndisc"]
    return items


def _judge(groups: dict) -> tuple[list[str], dict]:
    """groups: disc key -> [track numbers]. Each disc must hold as many files as its last track number."""
    problems, missing_all, multi = [], {}, len(groups) > 1
    for n, (key, nums) in enumerate(sorted(groups.items(), key=lambda kv: str(kv[0])), 1):
        numbered = [x for x in nums if x]
        if not numbered:
            continue
        last, have = max(numbered), len(nums)
        if have == last and len(set(numbered)) == have:
            continue
        label = f"disc {key if isinstance(key, int) and key else n}: " if multi else ""
        missing = sorted(set(range(1, last + 1)) - set(numbered))
        missing_all[key] = missing
        if have < last:
            shown = ", ".join(map(str, missing[:8])) + (" ..." if len(missing) > 8 else "")
            problems.append(f"{label}{have} of {last} tracks are here" + (f" (missing {shown})" if missing else ""))
        else:
            problems.append(f"{label}{have} files but the last track is {last} (duplicate or unnumbered files?)")
    return problems, missing_all


def completeness(files: list[Path], library: list[Path] | None = None) -> tuple[bool, str]:
    """Reads the track numbers first. An album is complete when each disc holds as many files as its last track number.
    `library` = tracks of the same album already filed: together they may complete it (an album that arrives in parts).
    Albums whose files carry no track numbers at all can't be judged and are let through."""
    items = _items(files)
    alone: dict = {}
    for i in items:
        alone.setdefault(i["disc"] or i["f"].parent, []).append(i["track"])
    problems, _ = _judge(alone)
    if not problems:
        return True, ""
    msg = "Waiting for the rest of the album: " + "; ".join(problems)
    if library:
        old = _items(library)
        seen = {(i["disc"], i["track"]) for i in old if i["track"]}
        if any(i["track"] and (i["disc"], i["track"]) in seen for i in items):
            return False, msg + ". It is processed once every track has arrived."      # same tracks twice: not a continuation
        both: dict = {}
        for i in items + old:
            both.setdefault(i["disc"], []).append(i["track"])
        again, _ = _judge(both)
        if not again:
            return True, f"Completes an album already in your library ({len(library)} track{'' if len(library) == 1 else 's'} there); these will be added to it."
        msg += f" (the {len(library)} already in your library don't cover it: {'; '.join(again)})"
    return False, msg + ". It is processed once every track has arrived."


def can_merge(incoming: list[Path], existing: list[Path]) -> bool:
    """Do these files belong in the same folder with no clash: numbered tracks, none of them present on both sides?"""
    new, old = _items(incoming), _items(existing)
    if not new or not old or not all(i["track"] for i in new + old):
        return False
    seen = {(i["disc"], i["track"]) for i in old}
    return not any((i["disc"], i["track"]) in seen for i in new)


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
    merge = bool(existing) and can_merge(incoming, existing)
    # an incoming copy that holds every track already there plus more, at no lower quality, completes the album
    if existing and more and not higher and not merge:
        if new["lossless"] != old["lossless"]:
            same = new["lossless"]
        elif new["lossless"]:
            same = new["depth"] * new["rate"] >= old["depth"] * old["rate"]
        else:
            same = new["kbps"] >= old["kbps"]
        keys = lambda fs: {(i["disc"], i["track"]) for i in _items(fs)}
        old_keys = keys(existing)
        higher = bool(same and 0 not in {t for _, t in old_keys} and old_keys <= keys(incoming))
    return {"upgrade": bool(more and higher and not merge), "merge": merge, "more": more, "higher": higher, "incoming": new["label"],
            "existing": old["label"] if existing else "no audio files"}
