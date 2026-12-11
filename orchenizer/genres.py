"""Collapse specific genres onto a user-defined set."""
import re
import shutil
from pathlib import Path

import yaml

DEFAULTS = {"max_genres": 1, "unmatched": "other", "other_name": "Other", "genres": {}}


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


def downsample(candidates: list[tuple[str, int]], rules: dict) -> list[str]:
    """candidates: (raw genre, weight) pairs. Returns the genres to write."""
    scores: dict[str, float] = {}
    order = list(rules["genres"])
    for raw, weight in candidates:
        cwords = set(_norm(raw).split())
        for canon, keywords in rules["genres"].items():
            best = 0
            for kw in keywords or []:
                k = _norm(str(kw))
                if k == _norm(raw):
                    best = max(best, 3)
                elif k and set(k.split()) <= cwords:
                    best = max(best, 1)
            if best:
                scores[canon] = scores.get(canon, 0) + best * max(weight, 1)
    if scores:
        ranked = sorted(scores, key=lambda c: (-scores[c], order.index(c)))
        return ranked[: int(rules["max_genres"])]
    mode = rules.get("unmatched", "other")
    if mode == "other":
        return [rules["other_name"]]
    if mode == "keep" and candidates:
        top = max(candidates, key=lambda c: c[1])[0]
        return [top.title()]
    return []
