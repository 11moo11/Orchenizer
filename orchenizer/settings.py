"""User settings persisted in /config/settings.json."""
import json
import os
import threading
from pathlib import Path

DEFAULTS = {"theme": "crate", "custom_css": "", "scripts_disabled": [], "script_settings": {}, "green_room": "", "auto_lookup": True, "yolo": False, "yolo_confidence": 95, "yolo_new_artists": True}


class Settings:
    def __init__(self, path: Path):
        self.path, self.lock = path, threading.Lock()

    def get(self) -> dict:
        with self.lock:
            data = dict(DEFAULTS)
            try:
                data.update(json.loads(self.path.read_text()))
            except (OSError, ValueError):
                pass
            return data

    def update(self, **changes) -> None:
        with self.lock:
            data = dict(DEFAULTS)
            try:
                data.update(json.loads(self.path.read_text()))
            except (OSError, ValueError):
                pass
            data.update(changes)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1))
            os.replace(tmp, self.path)
