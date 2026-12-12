"""The API calls an app needs: several items at once, new people, starting the AI steps by hand, undo, and the online lookup."""
from drollery import db
from test_app import png
from test_users import add_user, signed_in


def add(client, n):
    return client.post("/api/v1/items", files={"file": (f"f{n}.png", png(n), "image/png")}).json()["id"]


def test_tags_and_people_are_set_on_several_items_at_once(client):
    a, b = add(client, 1), add(client, 2)
    pid = client.post("/api/v1/people", json={"name": "Ada", "first_name": "Ada", "surname": "Lovelace"})
    assert pid.status_code == 201 and pid.json()["name"] == "Ada"
    pid = pid.json()["id"]
    r = client.post("/api/v1/items/bulk", json={"ids": [a, b, 9999], "action": "tag_add", "tags": ["#Funny", "new"]})
    assert r.json() == {"done": 2, "gone": 1, "undo": None}
    assert client.get(f"/api/v1/items/{a}").json()["tags"] == ["funny", "new"]
    assert client.post("/api/v1/items/bulk", json={"ids": [a, b], "action": "person_add", "people": [pid]}).json()["done"] == 2
    assert [p["id"] for p in client.get(f"/api/v1/items/{b}").json()["people"]] == [pid]
    assert client.post("/api/v1/items/bulk", json={"ids": [a], "action": "tag_remove", "tags": ["new"]}).json()["done"] == 1
    assert client.get(f"/api/v1/items/{a}").json()["tags"] == ["funny"]


def test_bad_requests_are_answered_not_crashed(client):
    a = add(client, 1)
    assert client.post("/api/v1/items/bulk", json={"ids": [a], "action": "explode"}).status_code == 422
    assert client.post("/api/v1/items/bulk", json={"ids": [], "action": "delete"}).status_code == 422
    assert client.post("/api/v1/items/bulk", json={"ids": [a], "action": "tag_add", "tags": []}).status_code == 422
    assert client.post("/api/v1/items/bulk", json={"ids": [a], "action": "person_add", "people": [4242]}).status_code == 422
    assert client.post("/api/v1/items/bulk", content=b"[1]", headers={"content-type": "application/json"}).status_code == 422
    assert client.post("/api/v1/people", json={"name": " "}).status_code == 422
    assert client.post(f"/api/v1/items/{a}/process", json={"step": "fly"}).status_code == 422
    assert client.post("/api/v1/items/9999/process", json={}).status_code == 404
    assert client.post("/api/v1/undo/not-a-token").status_code == 410


def test_a_delete_can_be_taken_back(client):
    a = add(client, 1)
    r = client.post("/api/v1/items/bulk", json={"ids": [a], "action": "delete"}).json()
    assert r["done"] == 1 and r["undo"]
    assert client.get(f"/api/v1/items/{a}").status_code == 404
    assert client.post(f"/api/v1/undo/{r['undo']}").json() == {"restored": 1}
    assert client.get(f"/api/v1/items/{a}").status_code == 200


def test_the_ai_steps_start_by_hand_only_when_a_model_is_set_up(client):
    a = add(client, 1)
    assert client.post(f"/api/v1/items/{a}/process", json={"step": "describe"}).json()["queued"] == []      # nothing set up


def test_a_viewer_cannot_change_anything(client):
    a = add(client, 1)
    add_user(client, "vera", "viewer")
    vera = signed_in("vera")
    assert vera.post("/api/v1/items/bulk", json={"ids": [a], "action": "delete"}).status_code == 403
    assert vera.post("/api/v1/people", json={"name": "X"}).status_code == 403
    assert client.get(f"/api/v1/items/{a}").status_code == 200


def test_only_albums_and_movies_have_an_online_lookup(client):
    a = add(client, 1)
    assert client.get(f"/api/v1/items/{a}/lookup").status_code == 404
    assert client.post(f"/api/v1/items/{a}/lookup", json={"ref": "x"}).status_code == 404


def test_a_person_gets_all_the_fields_and_a_picture(client):
    r = client.post("/api/v1/people", json={"name": "Grace", "first_name": "Grace", "surname": "Hopper", "birthday": "1906-12-09", "gender": "female",
                                            "link": "https://example.org/grace"})
    assert r.status_code == 201 and r.json()["picture_url"] is None
    pid = r.json()["id"]
    with db.tx() as c:
        row = dict(c.execute("SELECT * FROM people WHERE id=?", (pid,)).fetchone())
    assert (row["birthday"], row["gender"], row["link"]) == ("1906-12-09", "female", "https://example.org/grace")
    up = client.post(f"/api/v1/people/{pid}/picture", files={"file": ("p.png", png(3), "image/png")})
    assert up.status_code == 200 and client.get(f"/people/{pid}/picture").status_code == 200
    assert client.post(f"/api/v1/people/{pid}/picture", files={"file": ("p.txt", b"no", "text/plain")}).status_code == 422
    assert client.post("/api/v1/people/9999/picture", files={"file": ("p.png", png(3), "image/png")}).status_code == 404
    assert client.post("/api/v1/people", json={"name": "X", "birthday": "yesterday"}).status_code == 422


def test_people_on_an_item_come_with_their_picture(client):
    a = add(client, 1)
    pid = client.post("/api/v1/people", json={"name": "Grace"}).json()["id"]
    client.post(f"/api/v1/people/{pid}/picture", files={"file": ("p.png", png(3), "image/png")})
    other = client.post("/api/v1/people", json={"name": "Plain"}).json()["id"]
    client.post("/api/v1/items/bulk", json={"ids": [a], "action": "person_add", "people": [pid, other]})
    got = {p["name"]: p["picture_url"] for p in client.get(f"/api/v1/items/{a}").json()["people"]}
    assert got["Grace"].startswith(f"/people/{pid}/picture") and got["Plain"] is None


def test_a_person_can_be_read_and_changed(client):
    pid = client.post("/api/v1/people", json={"name": "Grace", "first_name": "Grace", "surname": "Hopper", "gender": "female"}).json()["id"]
    got = client.get(f"/api/v1/people/{pid}").json()
    assert (got["name"], got["surname"], got["gender"], got["picture_url"]) == ("Grace", "Hopper", "female", None)
    r = client.patch(f"/api/v1/people/{pid}", json={"birthday": "1906-12-09", "link": "https://example.org/g"})
    assert r.status_code == 200 and r.json()["birthday"] == "1906-12-09" and r.json()["surname"] == "Hopper"      # the rest stays
    assert client.patch(f"/api/v1/people/{pid}", json={"gender": ""}).json()["gender"] == ""
    client.post(f"/api/v1/people/{pid}/picture", files={"file": ("p.png", png(3), "image/png")})
    assert client.get(f"/api/v1/people/{pid}").json()["picture_url"]
    assert client.patch(f"/api/v1/people/{pid}", json={"remove_picture": True}).json()["picture_url"] is None
    assert client.patch(f"/api/v1/people/{pid}", json={"birthday": "someday"}).status_code == 422
    assert client.patch("/api/v1/people/9999", json={"name": "x"}).status_code == 404
    assert client.get("/api/v1/people/9999").status_code == 404


def test_a_share_of_a_track_says_which_track(client):
    a = add(client, 1)
    made = client.post(f"/api/v1/items/{a}/shares", json={"expires_in": 3600}).json()
    assert made["track_title"] is None
    listed = client.get(f"/api/v1/items/{a}/shares").json()["shares"]
    assert [x["id"] for x in listed] == [made["id"]] and listed[0]["status"] == "active"
    assert client.delete(f"/api/v1/shares/{made['id']}").status_code == 204
    assert client.get(f"/api/v1/items/{a}/shares").json()["shares"] == []
