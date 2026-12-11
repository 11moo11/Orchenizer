"""User scripts: Python files in /config/scripts that hook into the pipeline."""
import hashlib
import importlib.util
import re
import shutil
import traceback
from collections import deque
from pathlib import Path
from types import SimpleNamespace

HOOKS = ("on_process", "on_filed")
# sha256 of earlier shipped versions of default scripts. A user's copy matching one of these was never
# edited, so it is safely upgraded to the current shipped version on startup.
LEGACY = {"10_genre_downsample.py": {"4ebbefd49bb17f70ad74bbdf3e2eff6afb69e3f8f24a50cf9d64c47078eb30d4"}}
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


# Optional: give this script its own tab in Settings. Values arrive as ctx.settings["key"].
# Remove the leading # on the next lines to try it.
# SETTINGS_TAB = {"label": "My script", "fields": [
#     {"key": "suffix", "label": "Suffix to add", "type": "text", "default": " [x]", "help": "Shown under the field"},
#     # types: text, number, bool, select (add "choices": [...]), textarea
# ]}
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
        for name, old in LEGACY.items():
            mine = self.dir / name
            if mine.exists() and hashlib.sha256(mine.read_bytes()).hexdigest() in old and self.has_default(name):
                self.reset_default(name)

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
                "tab": (getattr(mod, "SETTINGS_TAB", None) or {}).get("label") if mod and isinstance(getattr(mod, "SETTINGS_TAB", None), dict) else None,
                "default": self.has_default(p.name),
            })
        return out

    def tabs(self) -> list[dict]:
        """Settings tabs declared by enabled scripts via SETTINGS_TAB.

        {"label": "Genres", "page": "genres"}            -> a built-in page owned by the script
        {"label": "Mine", "fields": [{"key": ..}, ...]}  -> an auto-generated form
        """
        out, disabled = [], set(self.settings.get()["scripts_disabled"])
        for p in self.files():
            if p.name in disabled:
                continue
            mod, _ = self._load(p)
            spec = getattr(mod, "SETTINGS_TAB", None) if mod else None
            if isinstance(spec, dict) and spec.get("label"):
                page = spec.get("page")
                out.append({"slug": page or p.stem, "label": str(spec["label"]), "file": p.name,
                            "page": page, "fields": spec.get("fields") or []})
        return out

    def script_settings(self, file: str, fields: list[dict] | None = None) -> dict:
        if fields is None:
            mod, _ = self._load(self.dir / file)
            spec = getattr(mod, "SETTINGS_TAB", None) or {}
            fields = spec.get("fields") or []
        values = {f["key"]: f.get("default") for f in fields if "key" in f}
        values.update(self.settings.get()["script_settings"].get(file, {}))
        return values

    def context(self, file: str | None = None):
        c = self.cfg
        return SimpleNamespace(
            config_dir=c.config_dir, music_dir=c.music_dir, holding_dir=c.holding_dir,
            genre_rules=self.rules_fn, log=lambda msg: self.errors.append(f"[log] {msg}"),
            settings=self.script_settings(file) if file else {},
        )

    def run(self, hook: str, album: dict) -> None:
        disabled = set(self.settings.get()["scripts_disabled"])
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
                fn(album, self.context(p.name))
            except Exception as e:
                self.errors.append(f"{p.name} {hook}: {traceback.format_exc(limit=3)}")
                album.setdefault("notes", []).append(f"Script {p.name} failed: {e}")
