"""Cutting a clip or sound down to the part that matters: a new item from a background job, the original untouched."""
import io
import json
import subprocess

import pytest

from drollery import db, pipeline
from test_app import png
from test_card import colour, red_then_blue_video


def run_job(job_id):
    with db.tx() as c:
        job = dict(c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
    pipeline.run_job(job)
    with db.tx() as c:
        return dict(c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


@pytest.fixture()
def clip(client, tmp_path):
    """A 4 second clip: red for two seconds, then blue. With a title, tags and a person."""
    data = red_then_blue_video(tmp_path / "long.mp4")
    i = client.post("/api/v1/items", files={"file": ("long.mp4", data, "video/mp4")}).json()["id"]
    pid = client.post("/api/v1/people", json={"name": "Ada"}).json()["id"]
    client.patch(f"/api/v1/items/{i}", json={"title": "Long clip", "description": "Two colours", "tags": ["colours"], "people": [pid]})
    return i


def frame_colour(client, item_id, t):
    return colour(client.get(f"/api/v1/items/{item_id}/frame?t={t}").content)


def test_a_cut_is_a_new_item_with_the_part_and_everything_the_original_had(client, clip):
    r = client.post(f"/api/v1/items/{clip}/trim", json={"start": 2.0, "end": 3.5})
    assert r.status_code == 202
    job = run_job(r.json()["job_id"])
    assert job["status"] == "done", job["error"]
    new = json.loads(job["payload"])["result"]
    made = client.get(f"/api/v1/items/{new}").json()
    assert made["kind"] == "video" and made["title"] == "Long clip (cut)" and made["description"] == "Two colours"
    assert made["tags"] == ["colours"] and [p["name"] for p in made["people"]] == ["Ada"]
    assert 1.2 < made["duration"] < 1.8
    assert frame_colour(client, new, 0.2) == "blue"                      # the part after two seconds, not the start
    assert client.get(f"/api/v1/items/{clip}").status_code == 200       # the original is still there
    assert client.get(f"/api/v1/items/{clip}").json()["duration"] > 3.5


def test_replacing_moves_the_soundboard_entries_and_removes_the_original(client, tmp_path):
    mp3 = tmp_path / "boing.mp3"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=4", str(mp3)], check=True)
    sound = client.post("/api/v1/items", files={"file": ("boing.mp3", io.BytesIO(mp3.read_bytes()), "audio/mpeg")}).json()["id"]
    board = client.post("/api/v1/boards", json={"name": "Office"}).json()["id"]
    client.patch(f"/api/v1/boards/{board}", json={"sounds": [sound]})
    job_id = client.post(f"/api/v1/items/{sound}/trim", json={"start": 0, "end": 1, "replace": True}).json()["job_id"]
    with db.tx() as c:
        job = dict(c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
    pipeline.run_job(job)                                    # the job goes with the original it belonged to
    (new,) = [i["id"] for i in client.get("/api/v1/items").json()["items"]]
    assert client.get(f"/api/v1/items/{sound}").status_code == 404
    assert [s["id"] for s in client.get(f"/api/v1/boards/{board}").json()["sounds"]] == [new]


def test_a_sound_can_be_cut_too(client, tmp_path):
    mp3 = tmp_path / "tone.mp3"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=4", str(mp3)], check=True)
    i = client.post("/api/v1/items", files={"file": ("tone.mp3", io.BytesIO(mp3.read_bytes()), "audio/mpeg")}).json()["id"]
    job = run_job(client.post(f"/api/v1/items/{i}/trim", json={"start": 1, "end": 2.5}).json()["job_id"])
    assert job["status"] == "done", job["error"]
    made = client.get(f"/api/v1/items/{json.loads(job['payload'])['result']}").json()
    assert made["kind"] == "audio" and made["ext"] == ".mp3" and 1.2 < made["duration"] < 1.9


def test_nonsense_cuts_are_refused_up_front(client, clip):
    def cut(**body):
        return client.post(f"/api/v1/items/{clip}/trim", json=body).status_code
    assert cut(start=2, end=1) == 422 and cut(start=-1, end=1) == 422 and cut(start=0, end=0.05) == 422
    assert cut(start=10, end=12) == 422 and cut(start="a", end=1) == 422 and cut(start=1) == 422
    image = client.post("/api/v1/items", files={"file": ("p.png", png(4), "image/png")}).json()["id"]
    assert client.post(f"/api/v1/items/{image}/trim", json={"start": 0, "end": 1}).status_code == 422
    assert client.post("/api/v1/items/9999/trim", json={"start": 0, "end": 1}).status_code == 404
    assert cut(start=0, end=1) == 202 and cut(start=0, end=1) == 422      # one cut at a time for a clip


def test_the_web_page_and_form_work(client, clip):
    page = client.get(f"/items/{clip}/trim")
    assert page.status_code == 200 and 'id="trim-form"' in page.text and f'action="/items/{clip}/trim"' in page.text
    assert f'href="/items/{clip}/trim"' in client.get(f"/items/{clip}").text
    r = client.post(f"/items/{clip}/trim", data={"start": "0", "end": "1.5", "replace": ""}, follow_redirects=False)
    assert r.status_code == 303
    with db.tx() as c:
        job = c.execute("SELECT payload FROM jobs WHERE type='trim' AND item_id=?", (clip,)).fetchone()
    assert json.loads(job["payload"]) == {"start": 0.0, "end": 1.5, "replace": False}
    image = client.post("/api/v1/items", files={"file": ("p.png", png(5), "image/png")}).json()["id"]
    assert client.get(f"/items/{image}/trim").status_code == 404
