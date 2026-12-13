"""Cutting a clip down to the part that matters (checklist: nothing is changed in place).

The cut is made by ffmpeg in the background from the stored file and added to the library as a new item that keeps the
title (with "(cut)"), the description, the tags and the people of the original. The person can also let it take the original's
place: the original then goes to the short undo bin like any deleted item, and its soundboard entries move to the cut.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import time
from pathlib import Path

from . import db, people, pipeline, trash
from .config import get_settings
from .i18n import N_

KINDS = ("video", "audio")
MIN_SECONDS = 0.2                    # a cut shorter than this is a mistake
MARGIN = 512 * 1024 * 1024           # free space that must remain after the cut is made


class TrimError(pipeline.ConvertError):
    """A cut that cannot work by trying again: the job fails at once. The message is English."""


def check(item: dict, start: float, end: float) -> str:
    """"" when this cut can be made, else the English reason it cannot (a catalog key)."""
    if item["kind"] not in KINDS:
        return N_("Only clips and sounds can be cut")
    length = float(item["duration"] or 0)
    if not (start == start and end == end) or start < 0 or end <= start:       # also catches NaN
        return N_("The cut must start before it ends")
    if end - start < MIN_SECONDS:
        return N_("The cut is too short")
    if length and start >= length - MIN_SECONDS:
        return N_("The cut starts after the end of the file")
    return ""


def queue(item: dict, start: float, end: float, replace: bool) -> tuple[int, str]:
    """Queue the cut as a background job. Returns (job id, "") or (0, the English reason it cannot be made)."""
    problem = check(item, start, end)
    if problem:
        return 0, problem
    with db.tx() as c:
        if c.execute("SELECT 1 FROM jobs WHERE item_id=? AND type='trim' AND status IN ('queued','running')", (item["id"],)).fetchone():
            return 0, N_("This clip is being cut already")
        return db.enqueue(c, "trim", item["id"], json.dumps({"start": round(start, 3), "end": round(end, 3), "replace": bool(replace)})), ""


def command(item: dict, src: Path, out: Path, start: float, end: float) -> list[str]:
    """The ffmpeg call: start and end are read as positions in the source, the picture is cut exactly (not at the nearest key
    frame), so the video is encoded again; a sound is encoded again with its container's own codec."""
    end = min(end, float(item["duration"] or end))
    base = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", str(src)]
    if item["kind"] == "video":
        return base + ["-map", "0:v:0", "-map", "0:a?", "-sn", "-dn", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264",
                       "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)]
    return base + ["-vn", "-map", "0:a:0", str(out)]


def run(job: dict) -> None:
    s = get_settings()
    item = pipeline._item(job["item_id"])
    payload = json.loads(job["payload"] or "{}")
    start, end, replace = float(payload.get("start", -1)), float(payload.get("end", -1)), bool(payload.get("replace"))
    problem = check(item, start, end)
    if problem:
        raise TrimError(problem)
    src = pipeline.media_path(item)
    if not src.exists():
        raise TrimError("the file is missing on disk")
    if shutil.disk_usage(s.data_dir).free < src.stat().st_size + MARGIN:
        raise TrimError("there is not enough free disk space for a second copy of this file")
    ext = ".mp4" if item["kind"] == "video" else (item["ext"] or ".mp3")
    title = f"{item['title']} (cut)"[:120]
    with tempfile.TemporaryDirectory(dir=s.tmp_dir) as td:
        out = Path(td) / f"cut{ext}"
        r = pipeline._run_tool(command(item, src, out, start, end), 3600)
        if r.returncode != 0 or not out.exists() or out.stat().st_size == 0:
            raise TrimError((r.stderr or "").strip()[-800:] or f"ffmpeg ended with code {r.returncode}")
        stem = Path(item["original_name"] or item["title"]).stem or "clip"
        pipeline._check_cancelled()                  # the last moment: after this the cut is added (and may replace the original)
        new_id, created = pipeline.import_file(out, f"{stem} (cut){ext}", source_url=item["source_url"] or "", title=title, tags=list(item["tags"]))
    if not created:
        raise TrimError("this cut is already in the library")
    with db.tx() as c:
        c.execute("UPDATE items SET description=?, updated_at=? WHERE id=?", (item["description"], time.time(), new_id))
        for p in people.of_item(c, item["id"]):
            people.link(c, new_id, p["id"])
        db.reindex(c, new_id)
        c.execute("UPDATE jobs SET payload=? WHERE id=?", (json.dumps({**payload, "result": new_id}), job["id"]))
        if replace:
            c.execute("UPDATE OR IGNORE board_items SET item_id=? WHERE item_id=?", (new_id, item["id"]))
    if replace:
        trash.delete([pipeline._item(item["id"])])
