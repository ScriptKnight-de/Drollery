from __future__ import annotations

import os
import shutil
import tomllib
from functools import lru_cache
from importlib import resources
from pathlib import Path

from pydantic import BaseModel


class Provider(BaseModel):
    type: str = "none"
    base_url: str = ""
    model: str = ""
    api_key_env: str = ""
    timeout: int = 300
    language: str = ""
    prompt: str = ""
    command: str = ""
    langs: str = "eng"
    send_image: bool = True
    api_key: str = ""      # filled from the database for UI-defined models; never read from config.toml
    ui_defined: bool = False   # made in the web interface (set by aisettings.to_provider)

    @property
    def enabled(self) -> bool:
        return self.type not in ("", "none")


class Settings(BaseModel):
    max_upload_mb: int = 10240
    max_movie_mb: int = 16384         # one movie file (they are long)
    max_album_mb: int = 2048          # all the tracks of one album together (also the unpacked size of a ZIP)
    max_album_tracks: int = 500
    metadata_lookup: bool = True       # offer the online album lookup (MusicBrainz + Cover Art Archive); it only runs when someone asks for it
    metadata_user_agent: str = ""      # sent to those services; empty = just "Drollery/<version>". They ask for a contact URL here if you want to give one
    worker_concurrency: int = 1
    job_max_attempts: int = 3
    fetch_timeout: int = 900
    fetch_max_files: int = 4
    allow_private_fetch: bool = False  # False: a link is only fetched when it points at a public address (see netguard.py); True: fetch from anywhere
    backup_dir: str = ""               # where the automatic backups go; empty = the folder "backups" in the data folder. Point it at another disk or a mounted share for real protection
    allow_command_models: bool = False  # may a model added in the web interface run a program? (those in this file always may)
    fetch_allow_hosts: list[str] = []  # hosts, addresses or networks that may be fetched although they are private, e.g. ["nas.lan", "10.0.0.0/24"]
    transcribe: Provider = Provider()
    describe: Provider = Provider()
    # runtime values (not read from the TOML file)
    data_dir: Path = Path("data")
    cookie_secure: bool = False

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    @property
    def library_dir(self) -> Path:
        return self.data_dir / "library"

    @property
    def thumbs_dir(self) -> Path:
        return self.data_dir / "thumbs"

    @property
    def cards_dir(self) -> Path:
        return self.data_dir / "cards"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def backups_dir(self) -> Path:
        return Path(self.backup_dir).expanduser() if self.backup_dir.strip() else self.data_dir / "backups"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "drollery.db"


def _prepare(data_dir: Path) -> None:
    """Make the folders and say plainly which one cannot be written to (usually a mounted folder that Docker made as root)."""
    folders = [data_dir, *(data_dir / sub for sub in ("media", "library", "thumbs", "cards", "tmp"))]
    try:
        for folder in folders:
            folder.mkdir(parents=True, exist_ok=True)
        blocked = next((f for f in folders if not os.access(f, os.W_OK)), None)
    except PermissionError as e:
        blocked = Path(e.filename).parent
    if blocked:
        raise RuntimeError(f"Drollery cannot write to {blocked}. It runs as user {os.getuid()}: give that user the folder on the "
                           f"host that is mounted there, e.g. sudo chown -R {os.getuid()}:{os.getgid()} <folder>")


@lru_cache
def get_settings() -> Settings:
    data_dir = Path(os.environ.get("DROLLERY_DATA", "data")).resolve()
    _prepare(data_dir)
    cfg_path = data_dir / "config.toml"
    if not cfg_path.exists():
        default = resources.files("drollery").joinpath("config.default.toml")
        with resources.as_file(default) as src:
            shutil.copyfile(src, cfg_path)
    with cfg_path.open("rb") as f:
        raw = tomllib.load(f)
    return Settings(**raw, data_dir=data_dir, cookie_secure=os.environ.get("DROLLERY_COOKIE_SECURE", "") in ("1", "true", "yes"))
