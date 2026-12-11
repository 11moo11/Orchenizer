"""Fuzzy matching of an artist name against existing library folders."""
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from rapidfuzz import fuzz


def normalize(name: str) -> str:
    s = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = s.replace("&", " and ")
    s = re.sub(r"^the\s+", "", s.strip())
    s = re.sub(r"[^\w\s]", "", s)
    return re.sub(r"\s+", " ", s).strip()


def sanitize(name: str) -> str:
    """Make a string safe as a single path component."""
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip().strip(".")
    return s or "Unknown"


def score(a: str, b: str) -> int:
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0
    if na == nb:
        return 100
    # Short names are too easy to confuse ("Air"/"Aim"), so require an exact match.
    if min(len(na), len(nb)) <= 4:
        return 0
    return round(max(fuzz.ratio(na, nb), fuzz.token_sort_ratio(na, nb)))


@dataclass
class Match:
    folder: str | None   # existing folder to use, or None to create a new one
    score: int
    candidates: list[tuple[str, int]]


def list_artists(music_dir: Path, holding_dir: Path) -> list[str]:
    if not music_dir.is_dir():
        return []
    return sorted(
        p.name for p in music_dir.iterdir()
        if p.is_dir() and not p.name.startswith((".", "_")) and p.resolve() != holding_dir.resolve()
    )


def find_match(name: str, existing: list[str], threshold: int) -> Match:
    ranked = sorted(((f, score(name, f)) for f in existing), key=lambda x: -x[1])
    cands = [(f, s) for f, s in ranked if s > 0][:5]
    if cands and cands[0][1] >= threshold:
        return Match(cands[0][0], cands[0][1], cands)
    return Match(None, cands[0][1] if cands else 0, cands)


def resolve_exact(name: str, existing: list[str]) -> str | None:
    n = normalize(name)
    return next((f for f in existing if normalize(f) == n), None)
