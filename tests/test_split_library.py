"""The library on a disk of its own (docker-compose.content.yml)."""
import io
import shutil
import tempfile
from pathlib import Path

import pytest

from drollery import accounts, backup, config, db, library, restore, trash

from test_autobackup import make_item

ROOT = Path(__file__).parent.parent


@pytest.fixture()
def other_disk(client):
    """data/library as a link to a folder on another file system."""
    here = config.get_settings().data_dir
    if not Path("/dev/shm").is_dir() or Path("/dev/shm").stat().st_dev == here.stat().st_dev:
        pytest.skip("needs a second file system")
    there = Path(tempfile.mkdtemp(dir="/dev/shm"))
    shutil.rmtree(config.get_settings().library_dir)
    config.get_settings().library_dir.symlink_to(there)
    yield there
    shutil.rmtree(there, ignore_errors=True)


def _item(item_id):
    with db.tx() as c:
        return db.get_item(c, item_id)


def _file(item_id):
    item = _item(item_id)
    return config.get_settings().data_dir / item["folder"] / item["filename"]


def test_files_move_to_a_library_on_another_disk_and_deleting_stays_there(client, other_disk):
    item_id = make_item(client)
    library.sync(item_id)
    assert _file(item_id).is_file() and list(other_disk.rglob(_file(item_id).name)) and not list(other_disk.rglob("*.part"))
    token = trash.delete([_item(item_id)])
    assert list((other_disk / ".trash" / token).rglob("metadata.json"))                  # not copied to the data folder
    assert trash.restore(token) == 1 and _file(item_id).is_file() and not (other_disk / ".trash").exists()


def test_deleted_files_are_not_in_a_backup(client):
    item_id = make_item(client)
    library.sync(item_id)
    trash.delete([_item(item_id)])
    assert b"".join(backup.stream("full")) and backup.sizes()["content"] >= 0
    import tarfile
    names = tarfile.open(fileobj=io.BytesIO(b"".join(backup.stream("full"))), mode="r:gz").getnames()
    assert not [n for n in names if ".trash" in n]


def test_the_compose_override_mounts_only_the_library():
    assert "/data/library" in (ROOT / "docker-compose.content.yml").read_text()
    assert "${DROLLERY_DATA_DIR:-drollery-data}:/data" in (ROOT / "docker-compose.yml").read_text()


@pytest.mark.parametrize("room", [True, False])
def test_a_backup_restores_into_a_library_on_another_disk(tmp_path, monkeypatch, room):
    from test_restore import fresh, make_backup, post_restore
    if not Path("/dev/shm").is_dir() or Path("/dev/shm").stat().st_dev == tmp_path.stat().st_dev:
        pytest.skip("needs a second file system")
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("ffmpeg/ffprobe required")
    data = make_backup(tmp_path, monkeypatch)
    monkeypatch.setattr(restore, "MARGIN", 0)        # /dev/shm in a container is smaller than the margin kept free
    there = Path(tempfile.mkdtemp(dir="/dev/shm"))
    try:
        (tmp_path / "target").mkdir()
        (tmp_path / "target" / "library").symlink_to(there)
        with fresh(tmp_path, monkeypatch) as c:
            if not room:
                real = shutil.disk_usage
                monkeypatch.setattr(restore.shutil, "disk_usage", lambda p: real(p)._replace(free=0) if Path(p).name == "library" else real(p))
            r = post_restore(c, data)
            if room:
                assert r.status_code == 303 and len(list(there.rglob("*.png"))) == 2
            else:
                assert r.status_code != 303 and accounts.user_count() == 0 and not list(there.iterdir())      # nothing was touched
    finally:
        shutil.rmtree(there, ignore_errors=True)
        config.get_settings.cache_clear()


def test_a_folder_that_cannot_be_written_to_is_named(tmp_path, monkeypatch):
    import pytest

    from drollery import config

    monkeypatch.setattr(config.os, "access", lambda path, mode: False)      # as if the folder belonged to someone else (root can write anywhere, so no real one)
    with pytest.raises(RuntimeError, match="cannot write to .*data.*chown"):
        config._prepare(tmp_path / "data")
