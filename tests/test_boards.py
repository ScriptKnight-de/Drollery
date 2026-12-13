"""Soundboards: collections of sounds in a chosen order."""
import io
import subprocess

import pytest

from drollery import boards, db
from test_users import add_user, signed_in


@pytest.fixture()
def sounds(client, tmp_path):
    ids = []
    for n, name in enumerate(["boing", "coin", "fanfare"]):
        path = tmp_path / f"{name}.mp3"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency={300 + n * 100}:duration=1", str(path)], check=True)
        r = client.post("/api/v1/items", files={"file": (path.name, io.BytesIO(path.read_bytes()), "audio/mpeg")})
        ids.append(r.json()["id"])
    return ids


def make(client, name="Office") -> int:
    r = client.post("/boards", data={"name": name}, follow_redirects=False)
    return int(r.headers["location"].split("/")[2].split("?")[0])


def order(board_id: int) -> list[int]:
    with db.tx() as c:
        return boards.ids_of(c, board_id)


def test_a_board_holds_sounds_in_the_order_they_were_added(client, sounds):
    board = make(client)
    for item in sounds:
        client.post(f"/boards/{board}/add", data={"item_id": item})
    client.post(f"/boards/{board}/add", data={"item_id": sounds[0]})                   # twice does nothing
    assert order(board) == sounds
    page = client.get(f"/boards/{board}").text
    assert page.index("boing") < page.index("coin") < page.index("fanfare")
    assert f'data-src="/media/{sounds[0]}"' in page and "soundboard.js" in page and "data-drag" not in page
    assert "Office" in client.get("/boards").text and "3 sounds" in client.get("/boards").text


def test_the_order_is_changed_by_dragging_or_with_the_arrows(client, sounds):
    a, b, c_ = sounds
    board = make(client)
    for item in sounds:
        client.post(f"/boards/{board}/add", data={"item_id": item})
    assert client.post(f"/boards/{board}/order", data={"ids": f"{c_},{a},{b}"}).status_code == 204
    assert order(board) == [c_, a, b]
    client.post(f"/boards/{board}/order", data={"ids": f"{b},9999,{b}"})              # unknown and repeated ids, and some left out
    assert order(board) == [b, c_, a]
    client.post(f"/boards/{board}/move", data={"item_id": a, "step": -1})
    assert order(board) == [b, a, c_]
    client.post(f"/boards/{board}/move", data={"item_id": b, "step": -1})             # the first cannot go earlier
    assert order(board) == [b, a, c_]
    edit = client.get(f"/boards/{board}?edit=1").text
    assert "data-drag" in edit and "boards.js" in edit


def test_only_sounds_go_on_a_board_and_the_picker_offers_the_rest(client, sounds):
    picture = client.post("/api/v1/items", files={"file": ("p.png", io.BytesIO(__import__("test_app").png(3)), "image/png")}).json()["id"]
    board = make(client)
    client.post(f"/boards/{board}/add", data={"item_id": picture})
    client.post(f"/boards/{board}/add", data={"item_id": sounds[1]})
    assert order(board) == [sounds[1]]
    with db.tx() as c:
        assert {i["id"] for i in boards.candidates(c, board, "")} == {sounds[0], sounds[2]}
        assert [i["id"] for i in boards.candidates(c, board, "fanfare")] == [sounds[2]]


def test_from_a_sounds_page_onto_a_new_or_existing_board(client, sounds):
    page = client.get(f"/items/{sounds[0]}").text
    assert 'id="boards"' in page
    client.post(f"/items/{sounds[0]}/boards", data={"name": "  Reactions  "})
    with db.tx() as c:
        (board,) = boards.all_boards(c)
    assert board["name"] == "Reactions" and board["sounds"] == 1
    client.post(f"/items/{sounds[1]}/boards", data={"board_id": str(board["id"])})
    assert order(board["id"]) == sounds[:2]


def test_rename_remove_and_delete(client, sounds):
    board = make(client)
    client.post(f"/boards/{board}/add", data={"item_id": sounds[0]})
    client.post(f"/boards/{board}/rename", data={"name": "Home"})
    client.post(f"/boards/{board}/remove", data={"item_id": sounds[0]})
    assert order(board) == [] and "Home" in client.get(f"/boards/{board}").text
    client.post(f"/boards/{board}/delete")
    assert client.get(f"/boards/{board}").status_code == 404
    assert client.get(f"/items/{sounds[0]}").status_code == 200                      # the sound stays


def test_a_deleted_sound_leaves_its_boards_and_undo_brings_it_back(client, sounds):
    board = make(client)
    for item in sounds:
        client.post(f"/boards/{board}/add", data={"item_id": item})
    r = client.post(f"/items/{sounds[1]}/delete", follow_redirects=False)
    assert order(board) == [sounds[0], sounds[2]]
    client.post(f"/undo/{r.cookies['drollery_undo']}")
    assert order(board) == sounds


def test_a_viewer_plays_but_does_not_change(client, sounds):
    board = make(client)
    client.post(f"/boards/{board}/add", data={"item_id": sounds[0]})
    add_user(client, "vera", "viewer")
    v = signed_in("vera")
    page = v.get(f"/boards/{board}?edit=1").text
    assert "sound-play" in page and "data-drag" not in page and "/delete" not in page
    for path in ("/boards", f"/boards/{board}/add", f"/boards/{board}/order", f"/boards/{board}/delete", f"/items/{sounds[0]}/boards"):
        assert v.post(path, data={"item_id": sounds[0], "name": "x"}).status_code == 403, path
    assert order(board) == [sounds[0]]


def test_the_api_lists_creates_arranges_and_deletes(client, sounds):
    a, b, c_ = sounds
    made = client.post("/api/v1/boards", json={"name": "Phone"})
    assert made.status_code == 201 and made.json()["sounds"] == []
    board = made.json()["id"]
    got = client.patch(f"/api/v1/boards/{board}", json={"sounds": [c_, a, 9999, a]}).json()
    assert [s["id"] for s in got["sounds"]] == [c_, a]
    assert got["sounds"][0]["url"] == f"/media/{c_}" and "sha256" not in got["sounds"][0] and "folder" not in got["sounds"][0]
    got = client.patch(f"/api/v1/boards/{board}", json={"name": "Pocket", "sounds": [a, b]}).json()
    assert got["name"] == "Pocket" and [s["id"] for s in got["sounds"]] == [a, b]
    assert client.get("/api/v1/boards").json()["boards"] == [{"id": board, "name": "Pocket", "sounds": 2}]
    assert client.post("/api/v1/boards", json={"name": "  "}).status_code == 422
    assert client.delete(f"/api/v1/boards/{board}").status_code == 204
    assert client.get(f"/api/v1/boards/{board}").status_code == 404


def test_a_viewers_key_can_only_read_the_boards(client, sounds):
    from fastapi.testclient import TestClient

    from drollery import accounts
    from drollery.main import app
    board = client.post("/api/v1/boards", json={"name": "Phone"}).json()["id"]
    add_user(client, "vera", "viewer")
    _id, token = accounts.create_api_key(accounts.get_user_by_name("vera")["id"], "phone", "app")
    bare, auth = TestClient(app), {"Authorization": f"Bearer {token}"}
    assert bare.get(f"/api/v1/boards/{board}", headers=auth).status_code == 200
    assert bare.patch(f"/api/v1/boards/{board}", headers=auth, json={"sounds": []}).status_code == 403
    assert bare.delete(f"/api/v1/boards/{board}", headers=auth).status_code == 403


def test_a_change_made_from_an_old_list_is_refused(client, sounds):
    a, b, c_ = sounds
    board = client.post("/api/v1/boards", json={"name": "Office"}).json()["id"]
    assert client.patch(f"/api/v1/boards/{board}", json={"sounds": [a], "expected": []}).status_code == 200
    late = client.patch(f"/api/v1/boards/{board}", json={"sounds": [b], "expected": [], "name": "Late"})
    assert late.status_code == 409 and order(board) == [a]
    assert client.get(f"/api/v1/boards/{board}").json()["name"] == "Office"          # nothing of it happened
    assert client.patch(f"/api/v1/boards/{board}", json={"sounds": [a, c_], "expected": [a]}).status_code == 200
    assert client.patch(f"/api/v1/boards/{board}", json={"sounds": [c_]}).status_code == 200 and order(board) == [c_]
