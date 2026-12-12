"""API calls for several items at once, for making people, for starting the background steps by hand and for the online lookup
of album and movie details: what an app needs besides browsing and clipping."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile

from . import albums, bulk, db, imdb, i18n, metadata, movies, people, pipeline, trash
from .config import get_settings
from .deps import api_auth
from .i18n import t
from .metadata import MetadataError

api = APIRouter(prefix="/api/v1", dependencies=[Depends(api_auth)])

STEPS = ("transcribe", "describe")


async def _body(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(422, "send a JSON object") from None
    if not isinstance(body, dict):
        raise HTTPException(422, "send a JSON object")
    return body


def _ints(value) -> list[int]:
    return [x for x in value if isinstance(x, int) and not isinstance(x, bool)] if isinstance(value, list) else []


@api.post("/items/bulk")
async def api_bulk(request: Request):
    """{"ids": [..], "action": "tag_add"|"tag_remove"|"person_add"|"person_remove"|"ai"|"delete", "tags": [..], "people": [ids], "step": ""}.
    A delete can be taken back for a minute with POST /api/v1/undo/{undo}."""
    body = await _body(request)
    tags = [str(x) for x in body["tags"]] if isinstance(body.get("tags"), list) else []
    try:
        r = await asyncio.to_thread(bulk.run, str(body.get("action", "")), bulk.ids_of(_ints(body.get("ids"))), tags,
                                    _ints(body.get("people")), str(body.get("step", "")))
    except bulk.BulkError as e:
        raise HTTPException(422, f"at most {bulk.MAX} items at once" if str(e) == "TOO_MANY" else t(str(e))) from None
    return {"done": r.done, "gone": r.gone, "undo": r.undo or None}


@api.post("/undo/{token}")
def api_undo(token: str):
    n = trash.restore(token)
    if not n:
        raise HTTPException(410, "too late: this can no longer be undone")
    return {"restored": n}


@api.post("/people", status_code=201)
async def api_create_person(request: Request):
    """{"name" (the alias), "first_name", "surname", "birthday" (YYYY-MM-DD), "gender" (female, male, nonbinary, other), "link", "picture_url"};
    one of the names is needed. A picture can also be sent afterwards with POST /api/v1/people/{id}/picture."""
    from .routes_people import _save_picture
    body = await _body(request)
    text = lambda k: str(body.get(k) or "")
    try:
        data = people.clean(text("name"), text("birthday"), text("gender"), text("link"), text("first_name"), text("surname"))
        with db.tx() as c:
            pid = people.create(c, data)
        has_picture = False
        if text("picture_url").strip():
            try:
                has_picture = await _save_picture(pid, None, text("picture_url"))
            except people.PersonError:
                with db.tx() as c:
                    people.delete(c, pid)                    # nothing half-made is left behind
                raise
            if has_picture:
                with db.tx() as c:
                    c.execute("UPDATE people SET has_picture=1 WHERE id=?", (pid,))
    except people.PersonError as e:
        raise HTTPException(422, t(str(e))) from None
    return {"id": pid, "name": data["name"], "first_name": data["first_name"], "surname": data["surname"],
            "picture_url": f"/people/{pid}/picture" if has_picture else None}


def _person_json(p: dict) -> dict:
    return {"id": p["id"], "name": p["name"], "first_name": p["first_name"], "surname": p["surname"], "birthday": p["birthday"],
            "gender": p["gender"], "link": p["link"],
            "picture_url": f"/people/{p['id']}/picture?v={int(p['updated_at'] * 1000)}" if p["has_picture"] else None}


@api.get("/people/{person_id}")
def api_get_person(person_id: int):
    with db.tx() as c:
        p = people.get(c, person_id)
    if p is None:
        raise HTTPException(404, "person not found")
    return _person_json(p)


@api.patch("/people/{person_id}")
async def api_edit_person(person_id: int, request: Request):
    """Change a person: any of name (the alias), first_name, surname, birthday, gender, link (fields left out stay as they are),
    picture_url (fetched by the server) and remove_picture (true). A picture file goes to POST /api/v1/people/{id}/picture."""
    from .routes_people import _save_picture
    body = await _body(request)
    with db.tx() as c:
        p = people.get(c, person_id)
    if p is None:
        raise HTTPException(404, "person not found")
    pick = lambda k: str(body[k] or "") if k in body else str(p[k] or "")
    try:
        data = people.clean(pick("name"), pick("birthday"), pick("gender"), pick("link"), pick("first_name"), pick("surname"))
        got = await _save_picture(person_id, None, str(body.get("picture_url") or "")) if str(body.get("picture_url") or "").strip() else False
    except people.PersonError as e:
        raise HTTPException(422, t(str(e))) from None
    with db.tx() as c:
        people.update(c, person_id, data)
        if got:
            c.execute("UPDATE people SET has_picture=1 WHERE id=?", (person_id,))
        elif body.get("remove_picture") is True and p["has_picture"]:
            c.execute("UPDATE people SET has_picture=0 WHERE id=?", (person_id,))
            people.picture_path(person_id).unlink(missing_ok=True)
        p = people.get(c, person_id)
    return _person_json(p)


@api.post("/people/{person_id}/picture")
async def api_person_picture(person_id: int, file: UploadFile = File(...)):
    """Set (or replace) a person's picture with an uploaded image."""
    from .routes_people import _save_picture
    with db.tx() as c:
        if people.get(c, person_id) is None:
            raise HTTPException(404, "person not found")
    try:
        await _save_picture(person_id, file)
    except people.PersonError as e:
        raise HTTPException(422, t(str(e))) from None
    with db.tx() as c:
        c.execute("UPDATE people SET has_picture=1, updated_at=? WHERE id=?", (__import__("time").time(), person_id))
    return {"id": person_id, "picture_url": f"/people/{person_id}/picture"}


@api.post("/items/{item_id}/process", status_code=202)
async def api_process(item_id: int, request: Request):
    """Start the AI steps by hand: {"step": "transcribe"} or {"step": "describe"} (tags and description), or no step for what fits the item.
    Returns what was queued: an empty list means no model is set up for it, or it does not apply to this kind of item."""
    body = await _body(request)
    step = str(body.get("step", ""))
    if step not in ("", *STEPS):
        raise HTTPException(422, "step must be transcribe or describe")
    with db.tx() as c:
        if db.get_item(c, item_id) is None:
            raise HTTPException(404, "item not found")
        busy = c.execute("SELECT 1 FROM jobs WHERE item_id=? AND status IN ('queued','running')", (item_id,)).fetchone()
        queued = [] if busy else pipeline.plan_jobs(c, item_id, step)
    return {"queued": queued, "busy": bool(busy)}


# --------------------------------------------------------------- online lookup

def _lookup_item(item_id: int) -> dict:
    if not get_settings().metadata_lookup:
        raise HTTPException(404, "online lookup is switched off")
    with db.tx() as c:
        item = db.get_item(c, item_id)
    if item is None or item["kind"] not in ("album", "movie"):
        raise HTTPException(404, "only albums and movies have an online lookup")
    return item


@api.get("/items/{item_id}/lookup")
async def api_lookup(item_id: int, q: str = ""):
    """Releases (albums, from MusicBrainz) or titles (movies, from TMDB or IMDb) that match q, or the item's own title."""
    item = _lookup_item(item_id)
    try:
        if item["kind"] == "album":
            with db.tx() as c:
                album = albums.get(c, item_id)
            found = await asyncio.to_thread(metadata.search, q.strip() or item["title"], "" if q.strip() else (album or {}).get("artist", ""))
            return {"kind": "album", "candidates": [{"ref": r.mbid, "title": r.title, "by": r.artist, "year": r.date[:4], "note": " · ".join(
                x for x in (r.country, r.label, f"{r.tracks} tracks" if r.tracks else "", r.note) if x)} for r in found]}
        with db.tx() as c:
            movie = movies.get(c, item_id)
        found = await asyncio.to_thread(imdb.search, q.strip() or (movie or {}).get("original_title") or item["title"], i18n.current())
        return {"kind": "movie", "candidates": [{"ref": r.ref, "title": r.title, "by": r.cast, "year": r.year, "note": r.kind} for r in found]}
    except MetadataError as e:
        raise HTTPException(502, str(e)) from None


@api.post("/items/{item_id}/lookup")
async def api_lookup_apply(item_id: int, request: Request):
    """{"ref": <a candidate's ref>, "take": [..]}. take is any of title, details, cover (albums: also artist, tracks) or title, plot,
    details, poster (movies); without it the details and the cover or poster are taken over."""
    item = _lookup_item(item_id)
    body = await _body(request)
    ref = str(body.get("ref", "")).strip()
    album = item["kind"] == "album"
    allowed = ("title", "artist", "details", "cover", "tracks") if album else ("title", "plot", "details", "poster")
    take = {x for x in body.get("take", ("details", "cover" if album else "poster")) if x in allowed} if isinstance(body.get("take", []), list) else set()
    if not ref or not take:
        raise HTTPException(422, "send the ref of a candidate and what to take over")
    try:
        if album:
            rel = await asyncio.to_thread(metadata.release, ref)
            cover = await asyncio.to_thread(metadata.cover, ref) if "cover" in take else None
            titles = {}
            if "tracks" in take:
                with db.tx() as c:
                    mine = albums.tracks_of(c, item_id)
                match = metadata.match_tracks([{"id": x["id"], "title": x["title"], "duration": x["duration"]} for x in mine], rel.tracks)
                titles = {tid: rel.tracks[at].title for tid, at in match.items()}
            done = await asyncio.to_thread(albums.apply_details, item_id, rel, cover, title="title" in take, artist="artist" in take,
                                           details="details" in take, cover="cover" in take, track_titles=titles)
        else:
            info = await asyncio.to_thread(imdb.title, ref, i18n.current())
            poster = await asyncio.to_thread(imdb.poster, info.poster) if "poster" in take else None
            done = await asyncio.to_thread(movies.apply_details, item_id, info, poster, title="title" in take, plot="plot" in take,
                                           details="details" in take, poster="poster" in take)
    except MetadataError as e:
        raise HTTPException(502, str(e)) from None
    return {"changed": list(done)}
