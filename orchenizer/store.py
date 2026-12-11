"""Tiny JSON-file state store."""
import json
import os
import threading
from pathlib import Path


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.data: dict[str, dict] = {}
        if path.exists():
            try:
                self.data = json.loads(path.read_text())
            except (OSError, ValueError):
                self.data = {}

    def get(self, key: str) -> dict | None:
        with self.lock:
            return self.data.get(key)

    def put(self, key: str, value: dict) -> None:
        with self.lock:
            self.data[key] = value
            self._flush()

    def delete(self, key: str) -> None:
        with self.lock:
            self.data.pop(key, None)
            self._flush()

    def all(self) -> dict[str, dict]:
        with self.lock:
            return dict(self.data)

    def _flush(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1))
        os.replace(tmp, self.path)
