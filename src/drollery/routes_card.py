"""Custom card images: pick a video frame, crop a square, and show it on the library page."""
from __future__ import annotations

import asyncio
import math
import tempfile
import time
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response

from . import albums, db, media, pipeline
from .config import get_settings
from .deps import api_auth, item_or_404, json_body, web_auth
from . import i18n
from .i18n import N_
from .web import flash_redirect, jpeg_response, render

router = APIRouter(dependencies=[Depends(web_auth)])
files = APIRouter(dependencies=[Depends(api_auth)])
api = APIRouter(prefix="/api/v1", dependencies=[Depends(api_auth)])


def _item(item_id: int, allow_empty: bool = False) -> dict:
    with db.tx() as c:
        item = db.get_item(c, item_id)
    if item is None:
        raise HTTPException(404, "item not found")
    if item["kind"] == "audio":
        raise HTTPException(404, "audio has no picture to crop")
    if item["kind"] == "album" and not albums.cover_path(item).exists() and not allow_empty:
        raise HTTPException(404, "this album has no cover to crop")
    return item


def _source(item: dict):
    """(file, kind) the cropper reads: the file itself, or an album's cover (a picture)."""
    if item["kind"] == "album":
        return albums.cover_path(item), "image"
    if pipeline.card_source_path(item).exists():
        return pipeline.card_source_path(item), "image"
    return pipeline.media_path(item), media.media_kind(item["kind"])


def default_time(item: dict) -> float:
    """Where the automatic thumbnail was taken (matches media.make_thumb)."""
    return round(min(1.0, (item["duration"] or 0) / 2), 2) if media.media_kind(item["kind"]) == "video" else 0.0


@router.get("/items/{item_id}/card")
def card_page(request: Request, item_id: int):
    item = _item(item_id, allow_empty=True)           # an album without a cover still gets the page, to bring a picture of its own
    t = item["card_t"] if item["card_t"] is not None else default_time(item)
    crop = None
    if item["has_card"] and item["card_x"] is not None:
        crop = {"x": item["card_x"], "y": item["card_y"], "s": item["card_s"]}
    has_picture = item["kind"] != "album" or albums.cover_path(item).exists()
    return render(request, "item_card.html", item=item, t=t, crop=crop, duration=item["duration"] or 0, has_picture=has_picture,
                  custom=item["kind"] != "album" and pipeline.card_source_path(item).exists())


@router.get("/items/{item_id}/frame")
def frame(item_id: int, t: float = 0.0):
    """The still the cropper works on: an image as-is, or the video frame at t seconds."""
    item = _item(item_id)
    if not math.isfinite(t) or t < 0:
        raise HTTPException(422, "t must be a number of seconds, zero or more")
    path, kind = _source(item)
    if not path.exists():
        raise HTTPException(404, "file missing on disk")
    if item["duration"] and kind == "video":
        t = min(t, max(item["duration"] - 0.05, 0))
    try:
        data = media.frame_jpeg(path, kind, t)
    except media.MediaError as e:
        raise HTTPException(422, str(e)) from None
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=60"})


def _fraction(value: float, name: str, lo: float, hi: float) -> float:
    if not math.isfinite(value) or not lo <= value <= hi:
        raise HTTPException(422, f"{name} must be between {lo} and {hi}")
    return value


def _render_card(item: dict, t: float, x: float, y: float, s: float) -> str:
    """Crop the card image of `item` from where the person put the square. Returns "" or the reason it did not work."""
    _fraction(x, "x", 0, 1), _fraction(y, "y", 0, 1), _fraction(s, "s", 0.02, 1)
    if not math.isfinite(t) or t < 0:
        raise HTTPException(422, "t must be zero or more")
    path, kind = _source(item)
    if kind != "video":
        t = 0.0
    elif item["duration"]:
        t = min(t, max(item["duration"] - 0.05, 0))
    try:
        media.make_card(path, pipeline.card_path(item), kind, t, x, y, s)
    except media.MediaError as e:
        return str(e)
    with db.tx() as c:
        c.execute("UPDATE items SET has_card=1, card_t=?, card_x=?, card_y=?, card_s=?, updated_at=? WHERE id=?",
                  (t if kind == "video" else None, x, y, s, time.time(), item["id"]))
    return ""


@router.post("/items/{item_id}/card")
def save_card(request: Request, item_id: int, t: float = Form(0.0), x: float = Form(...), y: float = Form(...), s: float = Form(...)):
    item = _item(item_id)
    problem = _render_card(item, t, x, y, s)
    if problem:
        return flash_redirect(f"/items/{item_id}/card", i18n.t("Could not make the card image: {error}", error=problem), "error")
    return flash_redirect(f"/items/{item_id}", i18n.t("Card image saved. It now shows on the library page"))


async def _use_picture(item: dict, image: UploadFile) -> str:
    """Make an uploaded picture the card image of `item` (a centred square of it). Returns "" or the English reason it did not work."""
    s = get_settings()
    s.tmp_dir.mkdir(parents=True, exist_ok=True)
    name = Path(image.filename or "").name
    if not name or not albums._is_image(name):
        return N_("Choose a picture first") if not name else N_("That is not a picture")
    limit = s.max_upload_mb * 1024 * 1024
    with tempfile.TemporaryDirectory(dir=s.tmp_dir) as td:
        raw = Path(td) / ("upload" + Path(name).suffix.lower())
        size = 0
        with raw.open("wb") as f:
            while chunk := await image.read(1 << 20):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"upload exceeds {s.max_upload_mb} MB")
                f.write(chunk)
        try:
            ok = media.make_cover(raw, pipeline.card_source_path(item))      # a JPEG of at most 1200 px
            info = media.probe(pipeline.card_source_path(item)) if ok else {}
        except media.MediaError:
            ok = False
    w, h = info.get("width"), info.get("height")
    if not ok or not w or not h:
        pipeline.card_source_path(item).unlink(missing_ok=True)
        return N_("That is not a picture")
    m = min(w, h)
    x, y = (1 - m / w) / 2, (1 - m / h) / 2
    media.make_card(pipeline.card_source_path(item), pipeline.card_path(item), "image", 0.0, x, y, 1.0)
    with db.tx() as c:
        c.execute("UPDATE items SET has_card=1, card_t=NULL, card_x=?, card_y=?, card_s=1, updated_at=? WHERE id=?", (x, y, time.time(), item["id"]))
    return ""


@router.post("/items/{item_id}/card/picture")
async def card_picture(item_id: int, image: UploadFile = File(...)):
    """Use a picture from the person's own device as the card image (the item's own file is never touched).
    It becomes the source the cropper works on, and a centred square of it is the card straight away."""
    item = _item(item_id)
    back = f"/items/{item_id}/card"
    if item["kind"] == "album":
        raise HTTPException(404, "albums bring a cover instead")
    problem = await _use_picture(item, image)
    if problem:
        return flash_redirect(back, i18n.t(problem), "error")
    return flash_redirect(back, i18n.t("Your picture is the card image now. Crop it below if you like"))


def _reset(item: dict) -> None:
    pipeline.card_path(item).unlink(missing_ok=True)
    pipeline.card_source_path(item).unlink(missing_ok=True)
    with db.tx() as c:
        c.execute("UPDATE items SET has_card=0, card_t=NULL, card_x=NULL, card_y=NULL, card_s=NULL, updated_at=? WHERE id=?", (time.time(), item["id"]))


@router.post("/items/{item_id}/card/reset")
def reset_card(item_id: int):
    _reset(_item(item_id))
    return flash_redirect(f"/items/{item_id}/card", i18n.t("Card image reset to automatic"))      # stays on the card page, so a popup stays open


@files.get("/card/{item_id}")
def card_file(item_id: int):
    item = item_or_404(item_id)
    path = pipeline.card_path(item)
    if not item["has_card"] or not path.exists():
        raise HTTPException(404, "no custom card image")
    return jpeg_response(path)


# -------------------------------------------------------------------- API (for apps)

api.add_api_route("/items/{item_id}/frame", frame, methods=["GET"])          # the still the square is cut from


@api.get("/items/{item_id}/card")
def api_card(item_id: int):
    """Where the card image comes from: t (the video second), x and y (the square's corner) and s (its side), each as a fraction;
    `custom` is true when it is cut from a picture of your own; `duration` is the video's length."""
    item = _item(item_id, allow_empty=True)
    set_ = bool(item["has_card"] and item["card_x"] is not None)
    return {"has_card": bool(item["has_card"]), "kind": item["kind"], "duration": item["duration"] or 0,
            "t": item["card_t"] if item["card_t"] is not None else default_time(item),
            "x": item["card_x"] if set_ else None, "y": item["card_y"] if set_ else None, "s": item["card_s"] if set_ else None,
            "custom": item["kind"] != "album" and pipeline.card_source_path(item).exists(),
            "has_picture": item["kind"] != "album" or albums.cover_path(item).exists()}


@api.put("/items/{item_id}/card")
async def api_set_card(item_id: int, request: Request):
    """{"t": seconds (video only), "x", "y", "s"}: cut the square and make it the card image."""
    item = _item(item_id)
    body = await json_body(request)
    try:
        t, x, y, s = (float(body.get(k, d)) for k, d in (("t", 0.0), ("x", None), ("y", None), ("s", None)))
    except (TypeError, ValueError):
        raise HTTPException(422, "send numbers for t, x, y and s") from None
    problem = await asyncio.to_thread(_render_card, item, t, x, y, s)
    if problem:
        raise HTTPException(422, f"could not make the card image: {problem}")
    return api_card(item_id)


@api.post("/items/{item_id}/card/picture")
async def api_card_picture(item_id: int, file: UploadFile = File(...)):
    """Use an uploaded picture: as the card image of a picture, GIF, video or movie, or as the cover of an album (crop it afterwards)."""
    item = _item(item_id, allow_empty=True)
    if item["kind"] == "album":
        s = get_settings()
        s.tmp_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=s.tmp_dir) as td:
            raw = Path(td) / ("upload" + Path(file.filename or "x.jpg").suffix.lower())
            size = 0
            with raw.open("wb") as f:
                while chunk := await file.read(1 << 20):
                    size += len(chunk)
                    if size > s.max_upload_mb * 1024 * 1024:
                        raise HTTPException(413, f"upload exceeds {s.max_upload_mb} MB")
                    f.write(chunk)
            if not albums._is_image(raw.name) or not await asyncio.to_thread(albums.replace_cover, item_id, raw):
                raise HTTPException(422, "that is not a picture")
    else:
        problem = await _use_picture(item, file)
        if problem:
            raise HTTPException(422, i18n.t(problem))
    return api_card(item_id)


@api.delete("/items/{item_id}/card")
def api_reset_card(item_id: int):
    """Back to the automatic card image."""
    _reset(_item(item_id, allow_empty=True))
    return api_card(item_id)
