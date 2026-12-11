"""Collapse specific genres onto a user-defined set.

How it works: every source genre (e.g. "symphonic black metal") is compared with the keywords of each
of your genres. An exact keyword match scores 3, a partial match (all the keyword's words appear in the
source genre) scores 1. That score is multiplied by the source genre's weight (MusicBrainz vote count),
and totals are summed per genre. The top `max_genres` win; ties go to the genre listed first.
"""
import re
import shutil
from pathlib import Path

import yaml

DEFAULTS = {"max_genres": 1, "unmatched": "other", "other_name": "Other", "genres": {}}
EXACT, PARTIAL = 3, 1


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[-_/]", " ", s.lower())).strip()


def load_rules(path: Path, default_file: Path | None = None) -> dict:
    """Load the rules file, seeding it from the bundled default on first run."""
    if not path.exists() and default_file and default_file.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(default_file, path)
    rules = dict(DEFAULTS)
    if path.exists():
        rules.update(yaml.safe_load(path.read_text()) or {})
    return rules


def save_rules(path: Path, rules: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {k: rules[k] for k in ("max_genres", "unmatched", "other_name", "genres")}
    path.write_text("# Edited from the Orchenizer settings page.\n"
                    + yaml.safe_dump(body, sort_keys=False, allow_unicode=True, width=1000))


def to_text(rules: dict) -> str:
    return "\n".join(f"{name}: {', '.join(str(k) for k in kws or [])}" for name, kws in rules["genres"].items())


def parse_text(text: str) -> tuple[dict, list[str]]:
    """'Metal: metal, doom' lines -> {'Metal': ['metal','doom']}, plus any errors."""
    out, errors = {}, []
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, rest = line.partition(":")
        name = name.strip()
        if not sep or not name:
            errors.append(f"Line {n}: expected 'Genre name: keyword, keyword'")
        elif name in out:
            errors.append(f"Line {n}: '{name}' is listed twice")
        else:
            out[name] = [k.strip() for k in rest.split(",") if k.strip()]
    return out, errors


def score(candidates: list[tuple[str, int]], rules: dict) -> dict[str, dict]:
    """genre -> {'score': total, 'hits': [(source genre, keyword, 'exact'|'partial', points)]}"""
    result: dict[str, dict] = {}
    for raw, weight in candidates:
        cwords = set(_norm(raw).split())
        for canon, keywords in rules["genres"].items():
            best = None
            for kw in keywords or []:
                k = _norm(str(kw))
                if k == _norm(raw):
                    kind, pts = "exact", EXACT
                elif k and set(k.split()) <= cwords:
                    kind, pts = "partial", PARTIAL
                else:
                    continue
                if best is None or pts > best[3]:
                    best = (raw, str(kw), kind, pts)
            if best:
                entry = result.setdefault(canon, {"score": 0, "hits": []})
                entry["score"] += best[3] * max(weight, 1)
                entry["hits"].append(best)
    return result


def downsample(candidates: list[tuple[str, int]], rules: dict) -> list[str]:
    """candidates: (raw genre, weight) pairs. Returns the genres to write."""
    scores = score(candidates, rules)
    if scores:
        order = list(rules["genres"])
        ranked = sorted(scores, key=lambda c: (-scores[c]["score"], order.index(c)))
        return ranked[: int(rules["max_genres"])]
    if not candidates:      # nothing is known about this album: don't invent a genre
        return []
    mode = rules.get("unmatched", "other")
    if mode == "other":
        return [rules["other_name"]]
    if mode == "keep":
        return [max(candidates, key=lambda c: c[1])[0].title()]
    return []


def core_default(candidates: list[tuple[str, int]]) -> list[str]:
    """What an album gets when no script has changed its genres: the best raw genre."""
    return [candidates[0][0].title()] if candidates else []
