import os
from dataclasses import dataclass
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    music_dir: Path
    holding_dir: Path
    config_dir: Path
    threshold: int = 88
    scan_interval: int = 30
    settle: int = 30
    embed_covers: bool = True
    mb_contact: str = "unset"
    port: int = 8080
    script_editor: bool = True

    @property
    def genres_file(self) -> Path:
        return self.config_dir / "genres.yml"

    @property
    def state_file(self) -> Path:
        return self.config_dir / "state.json"

    @classmethod
    def from_env(cls) -> "Config":
        music = Path(os.environ.get("MUSIC_DIR", "/music"))
        name = os.environ.get("HOLDING_NAME")
        if not name:  # not pinned: new installs use "_Green Room", but keep serving a pre-existing "_Holding"
            name = "_Holding" if (music / "_Holding").is_dir() and not (music / "_Green Room").is_dir() else "_Green Room"
        holding = music / name
        return cls(
            music_dir=music,
            holding_dir=holding,
            config_dir=Path(os.environ.get("CONFIG_DIR", "/config")),
            threshold=int(os.environ.get("ARTIST_MATCH_THRESHOLD", 88)),
            scan_interval=int(os.environ.get("SCAN_INTERVAL", 30)),
            settle=int(os.environ.get("SETTLE_SECONDS", 30)),
            embed_covers=_bool("EMBED_COVERS", True),
            mb_contact=os.environ.get("MB_CONTACT", "unset"),
            port=int(os.environ.get("PORT", 8080)),
            script_editor=_bool("SCRIPT_EDITOR", True),
        )
