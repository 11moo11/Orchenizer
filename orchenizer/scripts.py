"""User scripts: Python files in /config/scripts that hook into the pipeline."""
import importlib.util
import re
import shutil
import traceback
from collections import deque
from pathlib import Path
from types import SimpleNamespace

HOOKS = ("on_process", "on_filed")
NAME_RE = re.compile(r"^[A-Za-z0-9_\-]+\.py$")

TEMPLATE = '''"""Describe what this script does."""
NAME = "My script"
DESCRIPTION = "One line shown in Settings -> Scripts."


def on_process(album, ctx):
    """Runs when an album has been analysed and is about to wait for your review.

    `album` is a dict you can change. Useful keys:
      artist, album, year, tracks            what the tags / MusicBrainz say
      genres                                 list of genres that will be written (edit me!)
      genre_candidates                       [[genre, weight], ...] from MusicBrainz or the file tags
      dest_artist                            artist folder it will be filed under
      folder_name                            album folder name
      notes                                  list of warnings shown on the review card
    """
    # Example: strip "(Remastered)" from folder names
    # album["folder_name"] = album["folder_name"].replace(" (Remastered)", "")


def on_filed(album, ctx):
    """Runs after an album was approved and moved. album["dest"] is its path inside the library."""
    # ctx.log(f"filed {album['dest']}")
'''


class ScriptManager:
    def __init__(self, cfg, settings, rules_fn, default_dir: Path):
        self.cfg, self.settings, self.rules_fn, self.default_dir = cfg, settings, rules_fn, default_dir
        self.dir = cfg.config_dir / "scripts"
        self.errors: deque[str] = deque(maxlen=50)
        self._mods: dict[str, tuple[float, object | None, str]] = {}
        self._seed()

    def _seed(self) -> None:
        marker = self.dir / ".seeded"
        if not marker.exists():
            self.dir.mkdir(parents=True, exist_ok=True)
            for f in self.default_dir.glob("*.py"):
                if not (self.dir / f.name).exists():
                    shutil.copy(f, self.dir / f.name)
            marker.touch()

    def files(self) -> list[Path]:
        return sorted(p for p in self.dir.glob("*.py") if NAME_RE.match(p.name)) if self.dir.is_dir() else []

    def has_default(self, name: str) -> bool:
        return (self.default_dir / name).exists()

    def reset_default(self, name: str) -> None:
        shutil.copy(self.default_dir / name, self.dir / name)

    def _load(self, path: Path):
        mtime = path.stat().st_mtime_ns
        cached = self._mods.get(path.name)
        if cached and cached[0] == mtime:
            return cached[1], cached[2]
        mod, err = None, ""
        try:
            spec = importlib.util.spec_from_file_location(f"orchenizer_user_{path.stem}", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        except Exception:
            mod, err = None, traceback.format_exc(limit=3)
        self._mods[path.name] = (mtime, mod, err)
        return mod, err

    def listing(self) -> list[dict]:
        disabled = set(self.settings.get()["scripts_disabled"])
        out = []
        for p in self.files():
            mod, err = self._load(p)
            out.append({
                "file": p.name, "enabled": p.name not in disabled, "error": err,
                "name": getattr(mod, "NAME", p.stem), "description": getattr(mod, "DESCRIPTION", ""),
                "hooks": [h for h in HOOKS if mod and hasattr(mod, h)],
                "default": self.has_default(p.name),
            })
        return out

    def context(self):
        c = self.cfg
        return SimpleNamespace(
            config_dir=c.config_dir, music_dir=c.music_dir, holding_dir=c.holding_dir,
            genre_rules=self.rules_fn, log=lambda msg: self.errors.append(f"[log] {msg}"),
        )

    def run(self, hook: str, album: dict) -> None:
        disabled = set(self.settings.get()["scripts_disabled"])
        ctx = self.context()
        for p in self.files():
            if p.name in disabled:
                continue
            mod, err = self._load(p)
            fn = getattr(mod, hook, None) if mod else None
            if not fn:
                if err:
                    album.setdefault("notes", []).append(f"Script {p.name} failed to load")
                continue
            try:
                fn(album, ctx)
            except Exception as e:
                self.errors.append(f"{p.name} {hook}: {traceback.format_exc(limit=3)}")
                album.setdefault("notes", []).append(f"Script {p.name} failed: {e}")
