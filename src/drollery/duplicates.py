"""Finding items that look or sound alike. Byte-identical files are refused on import already, so what is left are copies
that differ in the bytes: a picture saved again at another size, a clip downloaded twice from different places, a song
in another bitrate.

Each item gets a small fingerprint, worked out once and kept:
  picture, GIF    the brightness steps of a 9x8 thumbnail (64 bits)
  video, movie    the same for three frames, and the length must match
  sound           how the loudness rises and falls over 65 slices, and the length must match
  album           artist, title and number of tracks
Two items are alike when their fingerprints differ in only a few bits. It is a hint, not a proof: nothing is ever deleted
by itself.
"""
from __future__ import annotations

import array
import subprocess
import time

from . import albums, db, pipeline

PICTURE_BITS, VIDEO_BITS, SOUND_BITS = 5, 18, 6      # how many bits may differ
SCAN_SECONDS = 20                                    # one press of the button works this long at most, then says what is left


def _gray(path, seek: float | None = None) -> bytes:
    at = ["-ss", f"{seek:.2f}"] if seek else []
    r = subprocess.run(["ffmpeg", "-v", "error", *at, "-i", str(path), "-frames:v", "1", "-vf", "scale=9:8,format=gray", "-f", "rawvideo", "-"],
                       capture_output=True, timeout=60)
    return r.stdout[:72]


def _steps(values) -> str:
    """One bit for every pair of neighbours: is the right one brighter (or louder)? A flat input says nothing: ''."""
    bits = "".join("1" if b > a else "0" for a, b in values)
    return bits if "1" in bits else ""


def _picture(path, seek: float | None = None) -> str:
    px = _gray(path, seek)
    if len(px) < 72:
        return ""
    return _steps((px[row * 9 + col], px[row * 9 + col + 1]) for row in range(8) for col in range(8))


def _sound(path) -> str:
    r = subprocess.run(["ffmpeg", "-v", "error", "-t", "600", "-i", str(path), "-vn", "-ac", "1", "-ar", "4000", "-f", "s16le", "-"],
                       capture_output=True, timeout=300)
    samples = array.array("h", r.stdout[:len(r.stdout) // 2 * 2])
    size = len(samples) // 65
    if not size:
        return ""
    loud = [sum(map(abs, samples[i * size:(i + 1) * size])) // size for i in range(65)]
    return _steps(zip(loud, loud[1:]))


def fingerprint(item: dict) -> str:
    """The fingerprint of one item as a string; empty when there is nothing to compare."""
    kind = item["kind"]
    if kind == "album":
        with db.tx() as c:
            info, n = albums.get(c, item["id"]) or {}, len(albums.tracks_of(c, item["id"]))
        return f"{db._fold(info.get('artist', ''))}|{db._fold(item['title'])}|{n}"
    path = pipeline.media_path(item)
    if not path.exists():
        return ""
    if kind in ("image", "gif"):
        return _picture(path)
    if kind == "audio":
        return _sound(path)
    length = item["duration"] or 0
    frames = [_picture(path, length * share) for share in (0.1, 0.5, 0.9)]
    return "".join(f or "0" * 64 for f in frames) if any(frames) else ""


def unchecked() -> int:
    with db.tx() as c:
        return c.execute("SELECT COUNT(*) FROM items WHERE id NOT IN (SELECT item_id FROM fingerprints)").fetchone()[0]


def scan(seconds: float = SCAN_SECONDS) -> int:
    """Fingerprint items that have none yet, for at most `seconds`. Returns how many are still left."""
    with db.tx() as c:
        todo = [r[0] for r in c.execute("SELECT id FROM items WHERE id NOT IN (SELECT item_id FROM fingerprints) ORDER BY id")]
    end = time.monotonic() + seconds
    for item_id in todo:
        with db.tx() as c:
            item = db.get_item(c, item_id)
        if item is None:
            continue
        try:
            value = fingerprint(item)
        except (OSError, subprocess.SubprocessError):
            value = ""                      # a file that cannot be read is not compared, and not tried again and again
        with db.tx() as c:
            if c.execute("SELECT 1 FROM items WHERE id=?", (item_id,)).fetchone():
                c.execute("INSERT OR REPLACE INTO fingerprints(item_id,hash) VALUES (?,?)", (item_id, value))
        if time.monotonic() > end:
            break
    return unchecked()


def _family(kind: str) -> str:
    return "video" if kind == "movie" else kind


def _same_length(a: dict, b: dict) -> bool:
    x, y = a["duration"] or 0, b["duration"] or 0
    return abs(x - y) <= max(1.0, 0.02 * max(x, y))


def _same_shape(a: dict, b: dict) -> bool:
    if not (a["width"] and a["height"] and b["width"] and b["height"]):
        return True
    x, y = a["width"] / a["height"], b["width"] / b["height"]
    return abs(x - y) <= 0.03 * max(x, y)


def _alike(family: str, a: dict, b: dict) -> bool:
    if family == "album":
        return a["hash"] == b["hash"]
    differ = (a["bits"] ^ b["bits"]).bit_count()
    if family == "audio":
        return differ <= SOUND_BITS and _same_length(a, b)
    if family == "video":
        return differ <= VIDEO_BITS and _same_length(a, b) and _same_shape(a, b)
    return differ <= PICTURE_BITS and _same_shape(a, b)


def groups() -> list[list[dict]]:
    """Sets of items that are alike, the biggest file of each set first. Pairs the person called different stay apart."""
    with db.tx() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT items.id, kind, title, size, width, height, duration, has_thumb, updated_at, f.hash FROM items "
            "JOIN fingerprints f ON f.item_id=items.id WHERE f.hash<>'' ORDER BY items.id")]
        ignored = {(r["a"], r["b"]) for r in c.execute("SELECT a, b FROM duplicate_ignored")}
    families: dict[str, list[dict]] = {}
    for r in rows:
        family = _family(r["kind"])
        if family != "album":
            r["bits"] = int(r["hash"], 2)
        families.setdefault(family, []).append(r)
    parent = {r["id"]: r["id"] for r in rows}

    def root(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for family, members in families.items():
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                if (a["id"], b["id"]) not in ignored and _alike(family, a, b):
                    parent[root(b["id"])] = root(a["id"])
    found: dict[int, list[dict]] = {}
    for r in rows:
        found.setdefault(root(r["id"]), []).append(r)
    return [sorted(g, key=lambda r: (-r["size"], r["id"])) for g in found.values() if len(g) > 1]


def ignore(ids: list[int]) -> None:
    """These are not copies of each other: do not show them together again."""
    ids = sorted(set(ids))
    with db.tx() as c:
        have = {r["id"] for r in c.execute(f"SELECT id FROM items WHERE id IN ({','.join('?' * len(ids))})", ids)} if ids else set()
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                if a in have and b in have:
                    c.execute("INSERT OR IGNORE INTO duplicate_ignored(a,b) VALUES (?,?)", (a, b))
