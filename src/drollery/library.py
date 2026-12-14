"""The files of the library in folders a person can read, each item with a metadata file beside it:

    library/Videos/2026/Funny cat (12)/Funny cat.mp4
                                       metadata.json
    library/Albums/The Jesters - Satire Hits (40)/01 Opening Fanfare.mp3
                                                  cover.jpg
                                                  metadata.json

The number in brackets is the item's id, so two items with the same title do not collide. Folders and files follow the
title: sync() is called after every change of an item (db.tx does it) and moves what has to move. It also brings over
what an older version stored under media/ by its hash; until that has worked for an item, items.folder is empty and the
old place is used.

The database stays the source of truth. metadata.json is written for people and other programs and is never read back.
Thumbnails, card images and browser-friendly copies can be made again and stay where they are.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path

from . import db
from .config import get_settings

log = logging.getLogger("drollery")

ROOT = "library"
METADATA = "metadata.json"
FOLDERS = {"image": "Images", "gif": "GIFs", "video": "Videos", "audio": "Sounds"}      # these get a folder for each year
_lock = threading.RLock()


def safe_name(text: str, limit: int = 120) -> str:
    """A title as a file name that every system accepts (Linux, Windows, a network share). `limit` counts bytes."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]+', " ", text or "")
    name = re.sub(r"\s+", " ", name).strip(" .")
    name = name.encode()[:limit].decode(errors="ignore").strip(" .")
    return name or "untitled"


def _album(c, item_id: int) -> dict:
    row = c.execute("SELECT * FROM albums WHERE item_id=?", (item_id,)).fetchone()
    return dict(row) if row else {}


def folder_for(item: dict, album: dict) -> str:
    """Where an item belongs, relative to the data folder."""
    tail = f" ({item['id']})"
    if item["kind"] == "album":
        top = "Audiobooks" if album.get("subtype") == "audiobook" else "Albums"
        name = " - ".join(x for x in (album.get("artist", ""), item["title"]) if x)
        return f"{ROOT}/{top}/{safe_name(name)}{tail}"
    if item["kind"] == "movie":
        return f"{ROOT}/Movies/{safe_name(item['title'])}{tail}"
    year = time.strftime("%Y", time.localtime(item["created_at"]))
    return f"{ROOT}/{FOLDERS.get(item['kind'], 'Other')}/{year}/{safe_name(item['title'])}{tail}"


def _move(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(f"{target} is already there")
    if source.stat().st_dev == target.parent.stat().st_dev:
        shutil.move(str(source), str(target))
        return
    # The library can be a disk of its own (docker-compose.content.yml): then moving means copying. Copy under a temporary
    # name first, so that an interrupted copy never sits where the finished one belongs.
    part = target.with_name(f".{target.name}.part")
    if part.is_dir():
        shutil.rmtree(part)
    if source.is_dir():
        shutil.copytree(source, part)
        os.replace(part, target)
        shutil.rmtree(source)
    else:
        shutil.copy2(source, part)
        os.replace(part, target)
        source.unlink()


def prune(folder: Path) -> None:
    """Remove folders that became empty, up to (not including) the library folder."""
    root = get_settings().data_dir / ROOT
    while folder != root and root in folder.parents:
        if folder.exists():
            try:
                folder.rmdir()
            except OSError:
                return
        folder = folder.parent


def _place_file(c, item: dict, folder: str) -> bool:
    """An item with one file: move it to folder/<title>.<ext>."""
    from . import pipeline
    data = get_settings().data_dir
    filename = safe_name(item["title"]) + item["ext"]
    now, new = pipeline.media_path(item), data / folder / filename
    if now != new and now.is_file():
        old_dir = data / item["folder"] if item["folder"] else None
        _move(now, new)
        if old_dir and old_dir != new.parent:
            (old_dir / METADATA).unlink(missing_ok=True)
            prune(old_dir)
    if not new.is_file():                            # nothing there (a restore without files): leave the row alone
        return False
    c.execute("UPDATE items SET folder=?, filename=? WHERE id=?", (folder, filename, item["id"]))
    c.commit()
    item.update(folder=folder, filename=filename)
    return True


def _place_album(c, item: dict, folder: str) -> bool:
    """An album: move its folder, then name the tracks "01 Title.ext" in their order."""
    from . import albums
    data = get_settings().data_dir
    now, new = albums.album_dir(item), data / folder
    if now != new and now.is_dir():
        _move(now, new)
        prune(now.parent)
    if not new.is_dir():
        return False
    c.execute("UPDATE items SET folder=? WHERE id=?", (folder, item["id"]))
    c.commit()
    item["folder"] = folder

    tracks = [dict(r) for r in c.execute("SELECT * FROM tracks WHERE item_id=? ORDER BY position, id", (item["id"],))]
    width = max(2, len(str(len(tracks))))
    wanted = {t["id"]: f"{t['position']:0{width}d} {safe_name(t['title'])}{Path(t['filename']).suffix}" for t in tracks}
    for t in tracks:                                 # a rename that was cut off between the file and its row
        if not (new / t["filename"]).is_file():
            for name in (wanted[t["id"]], f".renaming-{t['id']}{Path(t['filename']).suffix}"):
                if (new / name).is_file():
                    c.execute("UPDATE tracks SET filename=? WHERE id=?", (name, t["id"]))
                    c.commit()
                    t["filename"] = name
                    break
    changing = [t for t in tracks if t["filename"] != wanted[t["id"]] and (new / t["filename"]).is_file()]

    def rename(track: dict, name: str) -> None:
        _move(new / track["filename"], new / name)
        c.execute("UPDATE tracks SET filename=? WHERE id=?", (name, track["id"]))
        c.commit()                                   # file and row change together, so an interruption loses nothing
        track["filename"] = name

    for t in changing:                               # out of the way first: two tracks may be swapping their names
        rename(t, f".renaming-{t['id']}{Path(t['filename']).suffix}")
    for t in changing:
        rename(t, wanted[t["id"]])
    return True


def _iso(stamp: float | None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(stamp)) if stamp else ""


def _details(raw: str) -> dict:
    try:
        value = json.loads(raw or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def metadata(c, item: dict) -> dict:
    """Everything the library knows about an item, for the file beside it."""
    out = {k: item[k] for k in ("id", "kind", "title", "description", "tags", "ai_tags", "source_url", "original_name", "mime", "size",
                                "sha256", "duration", "width", "height", "transcript")}
    out["file"] = item.get("filename") or None
    out["added"], out["changed"] = _iso(item["created_at"]), _iso(item["updated_at"])
    out["people"] = [r["name"] for r in c.execute(
        "SELECT p.name FROM people p JOIN item_people ip ON ip.person_id=p.id WHERE ip.item_id=? ORDER BY p.name", (item["id"],))]
    if item["kind"] == "album":
        album = _album(c, item["id"])
        out["album"] = {k: album.get(k, "") for k in ("artist", "subtype", "year", "label", "mbid")} | {"details": _details(album.get("details", ""))}
        out["tracks"] = [{k: r[k] for k in ("position", "title", "filename", "original_name", "duration", "transcript")}
                         for r in c.execute("SELECT * FROM tracks WHERE item_id=? ORDER BY position", (item["id"],))]
    if item["kind"] == "movie":
        row = c.execute("SELECT * FROM movies WHERE item_id=?", (item["id"],)).fetchone()
        if row:
            out["movie"] = {k: row[k] for k in ("subtype", "original_title", "year", "imdb_id")} | {"details": _details(row["details"])}
    return out


def _write_metadata(folder: Path, data: dict) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    target = folder / METADATA
    if target.is_file() and target.read_text(encoding="utf-8") == text:
        return
    tmp = folder / f".{METADATA}.tmp"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)


def sync(item_id: int) -> bool:
    """Put one item where it belongs and write its metadata file. Never raises: when something cannot be moved the item
    stays where it was (and keeps working), and the log says why."""
    with _lock:
        c = db.connect()
        try:
            item = db.get_item(c, item_id)
            if item is None:
                return False
            folder = folder_for(item, _album(c, item_id) if item["kind"] == "album" else {})
            place = _place_album if item["kind"] == "album" else _place_file
            if not place(c, item, folder):
                return False
            _write_metadata(get_settings().data_dir / folder, metadata(c, item))
            return True
        except Exception:  # noqa: BLE001 - tidying up must never break the change that was just saved
            log.exception("could not tidy the files of item %s", item_id)
            return False
        finally:
            c.close()


def sync_all() -> None:
    """At start and after a restore: move what an older version stored, and repair anything that was interrupted."""
    with db.tx() as c:
        ids = [r[0] for r in c.execute("SELECT id FROM items ORDER BY id")]
        old = c.execute("SELECT COUNT(*) FROM items WHERE folder=''").fetchone()[0]
    if old:
        log.warning("moving the files of %s item(s) into %s", old, get_settings().data_dir / ROOT)
    for item_id in ids:
        sync(item_id)
    _drop_empty_old_folders()


def _drop_empty_old_folders() -> None:
    """The hash folders under media/ that the move emptied. Only at start, when nothing is being added."""
    media = get_settings().media_dir
    for folder in [*media.glob("[0-9a-f][0-9a-f]"), *media.glob("albums")]:
        try:
            folder.rmdir()                           # only succeeds when empty
        except OSError:
            pass
