"""The readable folders: where files go, that they follow the title, the metadata file, and the move from the old layout."""
import io
import json
import shutil
import time

from drollery import albums, db, library, pipeline
from drollery.config import get_settings
from test_album import album_id, mp3s, upload  # noqa: F401  (mp3s is a fixture)
from test_app import png


def add(client, name="funny cat.png", seed=10) -> dict:
    item_id = client.post("/api/v1/items", files={"file": (name, io.BytesIO(png(seed)), "image/png")}).json()["id"]
    return get(item_id)


def get(item_id: int) -> dict:
    with db.tx() as c:
        return db.get_item(c, item_id)


def folder_of(item: dict):
    return get_settings().data_dir / item["folder"]


def test_an_upload_lands_in_a_readable_folder_with_its_metadata(client):
    item = add(client)
    assert item["folder"] == f"library/Images/{time.strftime('%Y')}/funny cat ({item['id']})" and item["filename"] == "funny cat.png"
    assert pipeline.media_path(item).is_file() and pipeline.media_path(item).parent == folder_of(item)
    meta = json.loads((folder_of(item) / "metadata.json").read_text())
    assert meta["title"] == "funny cat" and meta["file"] == "funny cat.png" and meta["sha256"] == item["sha256"]
    assert client.get(f"/media/{item['id']}").status_code == 200


def test_the_folder_and_metadata_follow_an_edit(client):
    item = add(client)
    old = folder_of(item)
    client.post(f"/items/{item['id']}/edit", data={"title": 'Cat: the "sequel" / part 2', "tags": "cats"})
    item = get(item["id"])
    assert item["filename"] == "Cat the sequel part 2.png" and pipeline.media_path(item).is_file()
    assert not old.exists()
    meta = json.loads((folder_of(item) / "metadata.json").read_text())
    assert meta["title"] == 'Cat: the "sequel" / part 2' and meta["tags"] == ["cats"]


def test_names_cannot_leave_the_library():
    assert library.safe_name("../../etc/passwd") == "etc passwd"
    assert library.safe_name("...") == "untitled"
    assert len(library.safe_name("ä" * 500).encode()) <= 120


def test_files_of_the_old_layout_are_moved_at_start(client):
    item = add(client)
    s = get_settings()
    old = s.media_dir / item["sha256"][:2] / f"{item['sha256']}.png"        # as version 0.23 stored it
    old.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(pipeline.media_path(item)), str(old))
    shutil.rmtree(folder_of(item))
    with db.tx() as c:
        c.execute("UPDATE items SET folder='', filename=''")
    assert client.get(f"/media/{item['id']}").status_code == 200            # the old place still works
    library.sync_all()
    item = get(item["id"])
    assert item["folder"].startswith("library/Images/") and pipeline.media_path(item).is_file()
    assert not old.exists() and not old.parent.exists()


def test_an_interrupted_move_is_repaired(client):
    item = add(client)
    with db.tx() as c:
        c.execute("UPDATE items SET folder='', filename=''")               # the file moved, the row did not
    library.sync_all()
    assert pipeline.media_path(get(item["id"])).is_file()


def test_delete_and_undo_take_the_whole_folder(client):
    item = add(client)
    folder = folder_of(item)
    r = client.post(f"/items/{item['id']}/delete", follow_redirects=False)
    assert not folder.exists()
    client.post(f"/undo/{r.cookies['drollery_undo']}")
    assert (folder / "funny cat.png").is_file() and (folder / "metadata.json").is_file()
    assert client.delete(f"/api/v1/items/{item['id']}").status_code == 204
    assert not folder.exists()


def test_album_tracks_are_numbered_and_named_and_follow_a_reorder(client, mp3s):
    upload(client, [mp3s["one"], mp3s["two"]], title="Satire Hits", artist="The Jesters")
    aid = album_id(client)
    item = get(aid)
    assert item["folder"] == f"library/Albums/The Jesters - Satire Hits ({aid})"
    with db.tx() as c:
        first, second = albums.tracks_of(c, aid)
    assert [first["filename"], second["filename"]] == ["01 Opening Fanfare.mp3", "02 The King's Tax Return.mp3"]
    with db.tx() as c:                                                      # swap the two
        albums.save_tracks(c, aid, {first["id"]: first["title"], second["id"]: second["title"]}, {first["id"]: 2, second["id"]: 1})
    with db.tx() as c:
        a, b = albums.tracks_of(c, aid)
    assert [a["filename"], b["filename"]] == ["01 The King's Tax Return.mp3", "02 Opening Fanfare.mp3"]
    assert all(albums.track_path(get(aid), t).is_file() for t in (a, b))
    meta = json.loads((folder_of(get(aid)) / "metadata.json").read_text())
    assert [t["title"] for t in meta["tracks"]] == [a["title"], b["title"]]
