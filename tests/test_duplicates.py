import io
import subprocess

from drollery import db, duplicates


def picture(tmp_path, name: str, source: str, size: str) -> bytes:
    path = tmp_path / name
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"{source}=size=640x480:rate=1", "-frames:v", "1", "-vf", f"scale={size}", str(path)], check=True)
    return path.read_bytes()


def add(client, name: str, data: bytes) -> int:
    r = client.post("/api/v1/items", files={"file": (name, io.BytesIO(data), "application/octet-stream")})
    assert r.status_code == 201
    return r.json()["id"]


def test_the_same_picture_in_another_size_is_found_and_a_different_one_is_not(client, tmp_path):
    big = add(client, "big.png", picture(tmp_path, "big.png", "testsrc", "640:480"))
    small = add(client, "small.jpg", picture(tmp_path, "small.jpg", "testsrc", "320:240"))
    other = add(client, "other.png", picture(tmp_path, "other.png", "mandelbrot", "640:480"))
    page = client.get("/settings/duplicates").text
    assert "3 items have not been checked yet" in page
    assert client.post("/settings/duplicates/scan").status_code == 200
    (group,) = duplicates.groups()
    assert {r["id"] for r in group} == {big, small} and other not in {r["id"] for r in group}
    page = client.get("/settings/duplicates").text
    assert "These look alike" in page and f"/items/{small}/delete" in page


def test_not_duplicates_is_remembered_and_deleting_comes_back_to_the_list(client, tmp_path):
    a = add(client, "a.png", picture(tmp_path, "a.png", "testsrc", "640:480"))
    b = add(client, "b.jpg", picture(tmp_path, "b.jpg", "testsrc", "320:240"))
    duplicates.scan()
    assert len(duplicates.groups()) == 1
    client.post("/settings/duplicates/ignore", data={"ids": f"{a},{b}"})
    assert duplicates.groups() == []
    r = client.post(f"/items/{b}/delete", data={"next": "/settings/duplicates"}, follow_redirects=False)
    assert r.headers["location"] == "/settings/duplicates"
    with db.tx() as c:
        assert c.execute("SELECT COUNT(*) FROM fingerprints").fetchone()[0] == 1      # gone with its item
