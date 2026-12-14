"""Several accounts on one library: what each role may do, and managing them in Settings."""
import io

import pytest
from fastapi.testclient import TestClient

from drollery import accounts, db
from drollery.main import app
from test_app import png

PASSWORD = "long-enough-password-1"


def add_user(client, name: str, role: str) -> None:
    r = client.post("/settings/users", data={"username": name, "password": PASSWORD, "role": role})
    assert r.status_code == 200 and accounts.get_user_by_name(name)["role"] == role


def signed_in(name: str) -> TestClient:
    c = TestClient(app)
    c.post("/login", data={"username": name, "password": PASSWORD})
    assert c.get("/", follow_redirects=False).status_code == 200
    return c


def an_item(client) -> int:
    return client.post("/api/v1/items", files={"file": ("a.png", io.BytesIO(png(10)), "image/png")}).json()["id"]


def test_a_viewer_can_look_but_not_change(client):
    item = an_item(client)
    add_user(client, "vera", "viewer")
    v = signed_in("vera")
    for path in ("/", f"/items/{item}", f"/media/{item}", "/people", "/jobs", "/settings/profile", "/settings/security", "/settings/keys"):
        assert v.get(path).status_code == 200, path
    page = v.get(f"/items/{item}").text
    assert 'id="edit-tile"' not in page and 'id="share"' not in page and f"/items/{item}/delete" not in page
    assert 'id="uploader"' not in v.get("/").text
    for path in (f"/items/{item}/delete", f"/items/{item}/edit", f"/items/{item}/shares", "/items/bulk", "/add", "/jobs/delete-failed", "/people"):
        assert v.post(path, data={}).status_code == 403, path
    assert v.delete(f"/api/v1/items/{item}").status_code == 403
    assert v.get(f"/items/{item}/card").status_code == 403 and v.get(f"/api/v1/items/{item}/shares").status_code == 403
    with db.tx() as c:
        assert db.get_item(c, item) is not None


def test_a_viewers_api_key_is_read_only(client):
    item = an_item(client)
    add_user(client, "vera", "viewer")
    _id, token = accounts.create_api_key(accounts.get_user_by_name("vera")["id"], "phone", "app")
    bare, auth = TestClient(app), {"Authorization": f"Bearer {token}"}
    assert bare.get(f"/api/v1/items/{item}", headers=auth).status_code == 200
    assert bare.delete(f"/api/v1/items/{item}", headers=auth).status_code == 403
    assert bare.get("/api/v1/jobs", headers=auth).json()["can_edit"] is False
    for path in ("/api/v1/jobs/retry-failed", "/api/v1/jobs/delete-failed", "/api/v1/jobs/1/cancel"):
        assert bare.post(path, headers=auth).status_code == 403, path
    assert bare.delete("/api/v1/jobs/1", headers=auth).status_code == 403


def test_an_editor_changes_items_but_not_the_server(client):
    item = an_item(client)
    add_user(client, "eddie", "editor")
    e = signed_in("eddie")
    assert e.post(f"/items/{item}/edit", data={"title": "Renamed"}, follow_redirects=False).status_code == 303
    for path in ("/settings/tags", "/settings/shares", "/settings/duplicates"):
        assert e.get(path).status_code == 200, path
    for path in ("/settings/users", "/settings/ai", "/settings/cookies", "/settings/backup", "/settings/lookup", "/settings/impressum", "/settings/privacy"):
        assert e.get(path).status_code == 403, path
    assert e.post("/settings/users", data={"username": "mallory", "password": PASSWORD, "role": "admin"}).status_code == 403
    assert e.post("/settings/shares/public-url", data={"public_url": "https://evil.example"}).status_code == 403
    assert e.post("/settings/backup/download", data={"kind": "full"}).status_code == 403
    assert accounts.get_user_by_name("mallory") is None


def test_managing_users(client):
    add_user(client, "eddie", "editor")
    assert "That username is taken" in client.post("/settings/users", data={"username": "EDDIE", "password": PASSWORD, "role": "viewer"}).text
    eddie, me = accounts.get_user_by_name("eddie"), accounts.get_user_by_name("admin")
    e = signed_in("eddie")
    assert client.post(f"/settings/users/{eddie['id']}/role", data={"role": "viewer"}).status_code == 200
    assert e.get("/settings/tags").status_code == 403                       # applies at once
    client.post(f"/settings/users/{eddie['id']}/password", data={"password": "another-long-password-2"})
    assert e.get("/", follow_redirects=False).status_code == 303            # signed out everywhere
    assert client.post(f"/settings/users/{me['id']}/delete").status_code == 409
    assert client.post(f"/settings/users/{me['id']}/role", data={"role": "viewer"}).status_code == 409
    assert client.post(f"/settings/users/{eddie['id']}/delete").status_code == 200
    assert accounts.get_user_by_name("eddie") is None


@pytest.mark.parametrize("path", ["/settings/users", "/settings/backup"])
def test_signed_out_visitors_get_the_sign_in_page(client, path):
    assert TestClient(app).get(path, follow_redirects=False).headers["location"] == "/login"
