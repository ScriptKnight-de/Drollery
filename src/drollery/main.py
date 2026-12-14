from __future__ import annotations

import asyncio
import os
import json
import logging
import secrets
import shutil
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, access, accounts, albums, autobackup, boards, bulk, trim as trimming, db, i18n, library, media, movies, netguard, people, pipeline, shares, trash
from .config import get_settings
from .deps import LoginRequired, SetupRequired, api_auth, item_or_404, json_body, web_auth
from .upload_redirect import UploadRedirects
from .routes_auth import router as auth_router
from .routes_boards import api as boards_api_router, router as boards_router
from .routes_movie import api as movie_api_router, router as movie_router
from .routes_people import files as people_files_router
from .routes_people import router as people_router
from .routes_album import router as album_router, files as album_files_router, api as album_api_router
from .routes_card import api as card_api_router, files as card_files_router, router as card_router
from .routes_share import api as share_api_router, manage as share_manage_router, public as share_public_router, share_context, FILE_HEADERS
from .routes_settings import router as settings_router
from .routes_tags import router as tags_router
from .routes_tasks import api as tasks_api_router
from .i18n import t, tn
from .web import BASE, PAGE, flash_redirect, jpeg_response, public_item as _public, mark_cookies_secure, render, security_headers

log = logging.getLogger("drollery")


# ----------------------------------------------------------------- worker

async def _worker_loop(stop: asyncio.Event, slot: int, limit: list[int]) -> None:
    """Slot n works while the number of allowed jobs (limit[0]) is above n; when it is lowered the slot ends after its job."""
    while not stop.is_set() and slot < limit[0]:
        job = await asyncio.to_thread(db.claim_job)
        if job is None:
            try:
                await asyncio.wait_for(stop.wait(), timeout=2)
            except asyncio.TimeoutError:
                pass
            continue
        await asyncio.to_thread(pipeline.run_job, job)


async def _supervise(stop: asyncio.Event) -> None:
    """Keeps as many worker loops alive as Settings allow (accounts.worker_limit). A changed setting applies within two seconds."""
    limit, workers = [1], {}
    while not stop.is_set():
        limit[0] = await asyncio.to_thread(accounts.worker_limit)
        for slot in range(limit[0]):
            if slot not in workers or workers[slot].done():
                workers[slot] = asyncio.create_task(_worker_loop(stop, slot, limit))
        try:
            await asyncio.wait_for(stop.wait(), timeout=2)
        except asyncio.TimeoutError:
            pass
    await asyncio.gather(*workers.values(), return_exceptions=True)


async def _backup_scheduler(stop: asyncio.Event) -> None:
    """Once a minute: clean up what has expired, and make an automatic backup when one is due (off until switched on under Settings > Backup)."""
    try:
        await asyncio.wait_for(stop.wait(), timeout=60)            # not while the app is still starting up
        return
    except asyncio.TimeoutError:
        pass
    while not stop.is_set():
        try:
            await asyncio.to_thread(db.purge_expired)
        except Exception:  # noqa: BLE001 - the scheduler must not die
            log.exception("the clean-up failed")
        try:
            await asyncio.to_thread(autobackup.tick)
        except Exception:  # noqa: BLE001 - the scheduler must not die
            log.exception("the backup scheduler failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=60)
        except asyncio.TimeoutError:
            pass


def _announce_setup() -> None:
    code = accounts.get_setup_code()
    bar = "=" * 64
    print(f"\n{bar}\n  Drollery first-run setup\n  Open the web interface and create the admin account.\n"
          f"  Setup code: {code}\n{bar}\n", flush=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    if not os.access(s.library_dir, os.W_OK):              # a host folder mounted for the library that Docker made as root
        raise RuntimeError(f"Drollery cannot write to {s.library_dir}. It runs as user 1000: chown 1000:1000 the folder mounted there")
    db.init()
    trash.purge_old(everything=True)                       # a restart forgets the timers: nothing deleted stays around
    for old in s.tmp_dir.iterdir():
        shutil.rmtree(old, ignore_errors=True) if old.is_dir() else old.unlink(missing_ok=True)
    if accounts.user_count() == 0:
        _announce_setup()
    library.sync_all()                                     # files of an older version move into the readable folders
    with db.tx() as c:
        pipeline.plan_upkeep(c)
    stop = asyncio.Event()
    supervisor = asyncio.create_task(_supervise(stop))
    scheduler = asyncio.create_task(_backup_scheduler(stop))
    yield
    stop.set()
    pipeline.stop_tools()
    await asyncio.gather(supervisor, scheduler, return_exceptions=True)
    pipeline.resume_tools()                                # every job has ended (the tests start the app many times in one process)


# the interactive API docs are off: they would list every endpoint to anyone who can reach the port (the API is documented in the README)
app = FastAPI(title="Drollery", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


@app.get("/robots.txt", include_in_schema=False)
def robots_txt():
    """Crawlers are asked to stay away: this is a private library. Share links are the exception, because some messengers and
    sites (X among them) only draw a preview when they may fetch the page. Those pages still say noindex."""
    return PlainTextResponse("User-agent: *\nAllow: /s/\nDisallow: /\n")


@app.get("/favicon.ico", include_in_schema=False)
def favicon_ico():
    """Browsers ask for this path by habit, whatever the page says: answer with the same icon the pages name."""
    return FileResponse(BASE / "static" / "favicon.ico", media_type="image/vnd.microsoft.icon", headers={"Cache-Control": "public, max-age=86400"})


app.add_middleware(UploadRedirects)
app.include_router(auth_router)
app.include_router(settings_router)
app.include_router(tags_router)
app.include_router(boards_router)
app.include_router(boards_api_router)
app.include_router(tasks_api_router)
app.include_router(card_router)
app.include_router(card_files_router)
app.include_router(card_api_router)
app.include_router(movie_router)
app.include_router(movie_api_router)
app.include_router(people_router)
app.include_router(people_files_router)
app.include_router(album_router)
app.include_router(album_files_router)
app.include_router(album_api_router)
app.include_router(share_public_router)


@app.get("/impressum")
def impressum(request: Request):
    """Public on purpose: the legal notice must be readable without an account."""
    text, live = accounts.impressum()
    if not live:
        raise HTTPException(status_code=404)
    return render(request, "impressum.html", text=text)


@app.get("/privacy")
def privacy_notice(request: Request):
    """Public on purpose: a visitor of a share link must be able to read how their data is treated without an account."""
    text, live = accounts.privacy()
    if not live:
        raise HTTPException(status_code=404)
    return render(request, "privacy.html", text=text)
app.include_router(share_manage_router)
app.include_router(share_api_router)


@app.middleware("http")
async def protective_headers(request: Request, call_next):
    """A fresh nonce for every request (templates put it on their own inline scripts), and the security headers on the answer."""
    request.state.nonce = secrets.token_urlsafe(16)
    response = await call_next(request)
    mark_cookies_secure(request, response)
    response.headers.setdefault("X-Robots-Tag", "noindex, nofollow")       # a private library: nothing here is meant for a search engine
    for name, value in security_headers(request.state.nonce).items():
        response.headers.setdefault(name, value)
    if request.url.path.startswith("/static/"):
        # Without this a browser decides for itself how long to keep a stylesheet, and after an update it can keep an old one that
        # points at files the new version no longer has. "no-cache" means: ask first (the ETag makes that a tiny "not modified").
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


@app.middleware("http")
async def pick_language(request: Request, call_next):
    """The browser's cookie (set when a language is chosen in Settings), else its Accept-Language header."""
    code = i18n.normalize(request.cookies.get(i18n.COOKIE)) or i18n.from_accept_language(request.headers.get("accept-language", ""))
    i18n.set_language(code)
    return await call_next(request)


@app.middleware("http")
async def same_origin_for_browser_writes(request: Request, call_next):
    """Cookie-authenticated writes must come from this site. API-key (Bearer) requests are exempt."""
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and not request.headers.get("authorization"):
        origin = request.headers.get("origin")
        if origin and origin != "null" and urlparse(origin).netloc != request.headers.get("host", ""):
            return JSONResponse({"detail": "Cross-site request blocked"}, status_code=403)
    return await call_next(request)


@app.exception_handler(LoginRequired)
async def _login_redirect(request: Request, exc: LoginRequired):
    return RedirectResponse("/login", status_code=303)


@app.exception_handler(SetupRequired)
async def _setup_redirect(request: Request, exc: SetupRequired):
    return RedirectResponse("/setup", status_code=303)


@app.exception_handler(StarletteHTTPException)
async def _http_error(request: Request, exc: StarletteHTTPException):
    """Browsers get a friendly 404 page; the API and media routes keep JSON errors."""
    if (exc.status_code == 404 and "text/html" in request.headers.get("accept", "")
            and not request.url.path.startswith(("/api/", "/media/", "/thumb/"))):
        return render(request, "404.html", status_code=404)
    return await http_exception_handler(request, exc)


@app.get("/healthz")
def healthz():
    return {"ok": True}                      # no version here: anyone can call it (GET /api/v1/me tells a signed-in client the version)


# ---------------------------------------------------------------- helpers

async def _save_upload(up: UploadFile, as_movie: bool = False) -> tuple[int, bool]:
    s = get_settings()
    name = Path(up.filename or "upload").name
    kind, _mime = media.guess(name)  # raises MediaError for unsupported types
    if as_movie and kind != "video":
        raise media.MediaError("a movie must be a video file")
    limit = (s.max_movie_mb if as_movie else s.max_upload_mb) * 1024 * 1024
    with tempfile.NamedTemporaryFile(dir=s.tmp_dir, delete=False) as tmp:
        size = 0
        try:
            while chunk := await up.read(1 << 20):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"file exceeds {limit // 1048576} MB")
                tmp.write(chunk)
        except BaseException:
            Path(tmp.name).unlink(missing_ok=True)
            raise
    try:
        return await asyncio.to_thread(pipeline.import_file, Path(tmp.name), name, as_movie=as_movie)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def _parse_tags(raw: str) -> list[str]:
    return [t for t in raw.replace("#", " ").replace(",", " ").split() if t]


def _delete_item(item: dict) -> None:
    with db.tx() as c:
        c.execute("DELETE FROM items_fts WHERE rowid=?", (item["id"],))
        c.execute("DELETE FROM tracks_fts WHERE rowid IN (SELECT id FROM tracks WHERE item_id=?)", (item["id"],))
        c.execute("DELETE FROM items WHERE id=?", (item["id"],))
    if item["kind"] == "album":
        albums.remove_files(item)
    else:
        pipeline.media_path(item).unlink(missing_ok=True)
    if item.get("folder"):
        folder = get_settings().data_dir / item["folder"]
        (folder / library.METADATA).unlink(missing_ok=True)
        library.prune(folder)
    pipeline.web_path(item).unlink(missing_ok=True)
    pipeline.thumb_path(item).unlink(missing_ok=True)
    pipeline.card_path(item).unlink(missing_ok=True)
    pipeline.card_source_path(item).unlink(missing_ok=True)


# ------------------------------------------------------------------ files

@app.get("/media/{item_id}", dependencies=[Depends(api_auth)])
def media_file(item_id: int, original: int = 0):
    item = item_or_404(item_id)
    path, mime = pipeline.media_path(item), item["mime"]
    if not original and item["kind"] in ("video", "movie") and pipeline.web_path(item).exists():
        path, mime = pipeline.web_path(item), "video/mp4"        # the browser-friendly copy plays; ?original=1 is the file as it came
    if not path.exists():
        raise HTTPException(404, "file missing on disk")
    return FileResponse(path, media_type=mime, filename=item["original_name"] or None,
                        content_disposition_type="inline", headers={k: v for k, v in FILE_HEADERS.items() if k != "Cache-Control"})


@app.get("/thumb/{item_id}", dependencies=[Depends(api_auth)])
def thumb_file(item_id: int):
    item = item_or_404(item_id)
    path = pipeline.thumb_path(item)
    if not item["has_thumb"] or not path.exists():
        raise HTTPException(404, "no thumbnail")
    return jpeg_response(path)


# -------------------------------------------------------------------- API

@app.get("/api/v1/me", dependencies=[Depends(api_auth)])
def api_me(request: Request):
    u = request.state.user
    return {"username": u["username"], "via": "api_key" if "_api_key_id" in u else "session",
            "version": __version__}


@app.get("/api/v1/items", dependencies=[Depends(api_auth)])
def api_list(q: str = "", kind: str = "", tag: str = "", tag_source: str = "", limit: int = PAGE, offset: int = 0):
    with db.tx() as c:
        items = db.search(c, q, kind, tag, min(max(limit, 1), 200), max(offset, 0), tag_source)
    return {"items": [_public(i) for i in items]}


def _public_with_people(item: dict) -> dict:
    """One item as the API gives it, plus the people on it (the list calls leave them out: one query for each item)."""
    out = _public(item)
    with db.tx() as c:
        out["people"] = [{"id": p["id"], "name": p["name"],
                          "picture_url": f"/people/{p['id']}/picture?v={int(p['updated_at'] * 1000)}" if p["has_picture"] else None}
                         for p in people.of_item(c, item["id"])]
    return out


@app.get("/api/v1/items/{item_id}", dependencies=[Depends(api_auth)])
def api_get(item_id: int):
    return _public_with_people(item_or_404(item_id))


@app.post("/api/v1/items", dependencies=[Depends(api_auth)], status_code=201)
async def api_upload(file: UploadFile = File(...), title: str = Form(""), description: str = Form(""), tags: str = Form(""),
                     person_ids: str = Form("", alias="people")):
    """One file. Title, description, tags and people (ids, comma separated) may come with it, so that a client whose
    answer gets lost has not lost them too; they are used only for a file that is new here."""
    try:
        item_id, created = await _save_upload(file)
    except media.MediaError as e:
        raise HTTPException(415, str(e)) from None
    if created:
        with db.tx() as c:
            if title.strip():
                c.execute("UPDATE items SET title=?, title_locked=1 WHERE id=?", (title.strip()[:120], item_id))
            if description.strip():
                c.execute("UPDATE items SET description=? WHERE id=?", (description.strip()[:2000], item_id))
            words = tags.replace(",", " ").split()      # like the tags of PATCH: a "#" inside a name stays
            if words:
                db.set_user_tags(c, item_id, words)
            db.reindex(c, item_id)
            people.link_all(c, item_id, bulk.ids_of(person_ids))
    told = {"described": True} if created and (title or description or tags or person_ids) else {}
    return JSONResponse({"id": item_id, "created": created, **told}, status_code=201 if created else 200)


@app.post("/api/v1/ingest", dependencies=[Depends(api_auth)], status_code=202)
async def api_ingest(request: Request):
    body = await json_body(request)
    url = str(body.get("url", "")).strip()
    if not url.startswith(("http://", "https://")):
        raise HTTPException(422, "url must start with http:// or https://")
    try:
        await asyncio.to_thread(netguard.check_url, url)          # refuse private and local addresses up front
    except netguard.BlockedAddress as e:
        raise HTTPException(422, str(e)) from None
    payload: dict = {"url": url}
    clip = _clip_fields(body)
    if clip:
        payload["clip"] = clip
    referer = str(body.get("referer") or "").strip()[:2000]          # the page a clipper found the file on: some hosts only hand it out with that
    if referer.startswith(("http://", "https://")):
        payload["referer"] = referer
    with db.tx() as c:
        job_id = db.enqueue(c, "fetch", None, json.dumps(payload))
    return {"job_id": job_id}


def _clip_fields(body: dict) -> dict:
    """The optional title, description, tags and people a clipper sends with a link (cleaned, and capped)."""
    out: dict = {}
    if str(body.get("title") or "").strip():
        out["title"] = str(body["title"]).strip()[:120]
    if str(body.get("description") or "").strip():
        out["description"] = str(body["description"]).strip()[:2000]
    if isinstance(body.get("tags"), list):
        out["tags"] = [str(t)[:60] for t in body["tags"][:50] if str(t).strip()]
    if isinstance(body.get("people"), list):
        out["people"] = [p for p in body["people"][:50] if isinstance(p, int) and not isinstance(p, bool)]
    return out


@app.get("/api/v1/tags", dependencies=[Depends(api_auth)])
def api_tags(q: str = "", limit: int = 12):
    """Tags to offer while typing: those that contain q, or your most used ones when q is empty. Each comes with how many items carry it."""
    limit = max(1, min(limit, 50))
    with db.tx() as c:
        if q.strip():
            return db.suggest_tags(c, q, limit)
        rows = c.execute("SELECT tag, COUNT(DISTINCT item_id) AS n FROM tags WHERE source='user' GROUP BY tag ORDER BY n DESC, tag LIMIT ?", (limit,)).fetchall()
    return [{"tag": r["tag"], "n": r["n"]} for r in rows]


@app.get("/api/v1/people", dependencies=[Depends(api_auth)])
def api_people(q: str = "", limit: int = 12):
    """People to pick while typing: those whose alias or real name contains q, or the ones on the most items when q is empty."""
    limit = max(1, min(limit, 50))
    with db.tx() as c:
        found = people.search(c, q, limit) if q.strip() else people.everyone(c, sort="items")[:limit]
    return [{"id": p["id"], "name": p["name"], "first_name": p["first_name"], "surname": p["surname"],
             "picture_url": f"/people/{p['id']}/picture" if p["has_picture"] else None} for p in found]


@app.patch("/api/v1/items/{item_id}", dependencies=[Depends(api_auth)])
async def api_patch(item_id: int, request: Request):
    body = await json_body(request)
    item_or_404(item_id)
    with db.tx() as c:
        if "title" in body:
            c.execute("UPDATE items SET title=?, title_locked=1 WHERE id=?", (str(body["title"])[:120], item_id))
        if "description" in body:
            c.execute("UPDATE items SET description=? WHERE id=?", (str(body["description"])[:2000], item_id))
        if "tags" in body:
            if not isinstance(body["tags"], list):
                raise HTTPException(422, "tags must be a list")
            db.set_user_tags(c, item_id, [str(t) for t in body["tags"]])
        if isinstance(body.get("people"), list):                  # exactly these people, by id (ids that do not exist are ignored)
            want = [p for p in body["people"] if isinstance(p, int) and not isinstance(p, bool)]
            for p in people.of_item(c, item_id):
                if p["id"] not in want:
                    people.unlink(c, item_id, p["id"])
            for pid in want:
                if c.execute("SELECT 1 FROM people WHERE id=?", (pid,)).fetchone():
                    people.link(c, item_id, pid)
        c.execute("UPDATE items SET updated_at=? WHERE id=?", (time.time(), item_id))
        db.reindex(c, item_id)
    return _public_with_people(item_or_404(item_id))


@app.delete("/api/v1/items/{item_id}", dependencies=[Depends(api_auth)], status_code=204)
def api_delete(item_id: int):
    _delete_item(item_or_404(item_id))


@app.post("/api/v1/jobs/{job_id}/retry", dependencies=[Depends(api_auth)], status_code=202)
def api_retry_job(job_id: int):
    with db.tx() as c:
        row = c.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "job not found")
    if not db.retry_job(job_id):
        raise HTTPException(409, f"only failed jobs can be retried (this one is {row['status']})")
    return {"job_id": job_id, "status": "queued"}


def _jobs(limit: int) -> list[dict]:
    """The newest jobs, each with a `label` saying what it is for: the link being downloaded, or the item's title."""
    with db.tx() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT jobs.*, items.title AS item_title FROM jobs LEFT JOIN items ON items.id=jobs.item_id "
            "ORDER BY jobs.id DESC LIMIT ?", (limit,))]
        for r in rows:
            r["label"] = json.loads(r["payload"]).get("url", "") if r["type"] == "fetch" else (r.pop("item_title") or "")
            r.pop("item_title", None)
            if r["type"] == "transcribe_track":                       # "Album title · Track title"
                tr = c.execute("SELECT title FROM tracks WHERE id=?", (json.loads(r["payload"]).get("track_id", 0),)).fetchone()
                r["label"] = f"{r['label']} · {tr['title']}" if tr else r["label"]
    return rows


@app.get("/api/v1/jobs", dependencies=[Depends(api_auth)])
def api_jobs(request: Request, limit: int = 50):
    rows = _jobs(max(0, min(limit, 200)))
    for r in rows:
        r["cancellable"] = r["status"] == "queued" or (r["status"] == "running" and r["type"] in pipeline.CANCELLABLE)
    return {"jobs": rows, "can_edit": access.can_edit(request.state.user["role"])}


@app.post("/api/v1/jobs/retry-failed", dependencies=[Depends(api_auth)])
def api_retry_failed_jobs():
    return {"retried": db.retry_failed_jobs()}


@app.post("/api/v1/jobs/delete-failed", dependencies=[Depends(api_auth)])
def api_delete_failed_jobs():
    return {"deleted": db.delete_failed_jobs()}


def _job_status(job_id: int) -> str:
    with db.tx() as c:
        row = c.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "job not found")
    return row["status"]


@app.post("/api/v1/jobs/{job_id}/cancel", dependencies=[Depends(api_auth)])
def api_cancel_job(job_id: int):
    status = _job_status(job_id)
    if not pipeline.cancel_job(job_id):
        raise HTTPException(409, f"this job can't be cancelled (it is {status})")
    return {"job_id": job_id, "status": "failed"}


@app.delete("/api/v1/jobs/{job_id}", dependencies=[Depends(api_auth)], status_code=204)
def api_delete_job(job_id: int):
    status = _job_status(job_id)
    if not db.delete_failed_jobs(job_id):
        raise HTTPException(409, f"only failed jobs can be deleted (this one is {status})")


# --------------------------------------------------------------------- web

def _library_sig(c) -> str:
    """A short fingerprint of the library: it changes when an item is added, removed or changed, or a job starts or ends."""
    n, newest = c.execute("SELECT COUNT(*), COALESCE(MAX(updated_at), 0) FROM items").fetchone()
    pending = c.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]
    return f"{n}:{int(newest * 1000)}:{pending}"


@app.get("/library/pulse", dependencies=[Depends(web_auth)])
def library_pulse():
    """What the library page asks every few seconds, to show new cards when a background download has finished."""
    with db.tx() as c:
        sig = _library_sig(c)
    return JSONResponse({"sig": sig, "busy": not sig.endswith(":0")}, headers={"Cache-Control": "no-store"})


@app.get("/", dependencies=[Depends(web_auth)])
def home(request: Request, q: str = "", kind: str = "", tag: str = "", src: str = "", page: int = 0, person: str = "", sort: str = ""):
    page = max(page, 0)
    sort = sort if sort in db.SORTS or sort == "best" else ""
    src = src if src in ("user", "ai") else ""
    with db.tx() as c:
        person = int(person) if person.strip().isdigit() else 0          # the form sends person= (empty) when nobody is selected
        person_row = people.get(c, person) if person > 0 else None
        person = person_row["id"] if person_row else 0                 # an unknown person is simply not a filter
        items = db.search(c, q, kind, tag, PAGE, page * PAGE, src, person, sort)
        counts = {r["kind"]: r["n"] for r in c.execute("SELECT kind, COUNT(*) n FROM items GROUP BY kind")}
        pending = c.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]
        album_ids = [i["id"] for i in items if i["kind"] == "album"]
        album_info = albums.summaries(c, album_ids)
        movie_info = movies.summaries(c, [i["id"] for i in items if i["kind"] == "movie"])
        track_hits = albums.track_hits(c, q, album_ids) if q.strip() else {}
        sig = _library_sig(c)
    tpl = "grid.html" if request.headers.get("hx-request") and not request.headers.get("hx-boosted") else "index.html"
    return render(request, tpl, items=items, q=q, kind=kind, tag=tag, src=src, sort=sort, person_id=person, person_row=person_row, page=page, more=len(items) == PAGE, counts=counts, pending=pending, album_info=album_info, movie_info=movie_info, track_hits=track_hits, sig=sig)


@app.post("/add", dependencies=[Depends(web_auth)])
async def add(request: Request, files: list[UploadFile] = File(default=[]), url: str = Form("")):
    last = None
    for f in files:
        if not f.filename:
            continue
        try:
            last, _ = await _save_upload(f)
        except media.MediaError:
            continue
    if url.strip().startswith(("http://", "https://")):
        try:
            await asyncio.to_thread(netguard.check_url, url.strip())
        except netguard.BlockedAddress as e:
            return flash_redirect("/", e.message(), "error")
        with db.tx() as c:
            job_id = db.enqueue(c, "fetch", None, json.dumps({"url": url.strip()}))
        if request.headers.get("x-drollery-upload"):          # the progress bar of the library page follows the download itself
            return JSONResponse({"job": job_id})
        return RedirectResponse("/jobs", status_code=303)
    return RedirectResponse(f"/items/{last}" if last and len(files) == 1 else "/", status_code=303)


@app.get("/items/{item_id}", dependencies=[Depends(web_auth)])
def item_page(request: Request, item_id: int):
    item = item_or_404(item_id)
    with db.tx() as c:
        jobs = [dict(r) for r in c.execute("SELECT * FROM jobs WHERE item_id=? ORDER BY id DESC", (item_id,))]
        if item["kind"] == "album":
            q = request.query_params.get("q", "")
            return render(request, "album.html", item=item, album=albums.get(c, item_id), facts=albums.facts(albums.get(c, item_id)),
                          item_people=people.of_item(c, item_id), transcription=albums.transcription_state(c, item_id), matches=albums.matching_track_ids(c, q, item_id) if q.strip() else set(), q=q, tracks=albums.tracks_of(c, item_id), **share_context(request, item))
    with db.tx() as c:
        item_people = people.of_item(c, item_id)
        movie = movies.get(c, item_id) if item["kind"] == "movie" else None
        board_list = boards.all_boards(c) if item["kind"] == "audio" else []
        on_boards = boards.boards_with(c, item_id) if board_list else set()
    return render(request, "item.html", boards=board_list, on_boards=on_boards, item=item, jobs=jobs, item_people=item_people, movie=movie, movie_facts=movies.facts(movie) if movie else {},
                  subtypes=movies.SUBTYPES, web_copy=item["kind"] in ("video", "movie") and pipeline.web_path(item).exists(), **share_context(request, item))


@app.post("/items/bulk", dependencies=[Depends(web_auth)])
def items_bulk(ids: str = Form(""), action: str = Form(""), tags: str = Form(""), person_id: str = Form(""), step: str = Form(""),
               next: str = Form("/")):
    """One action for several items at once (the selection on the library page). `ids` is a comma separated list of item ids;
    `person_id` is one person id or several, comma separated."""
    back = shares.safe_next(next, "/")
    try:
        r = bulk.run(action, bulk.ids_of(ids), _parse_tags(tags), bulk.ids_of(person_id), step)
    except bulk.BulkError as e:
        message = t("That is too many at once: {n} items at most", n=bulk.MAX) if str(e) == "TOO_MANY" else t(str(e))
        return flash_redirect(back, message, "error")
    done, names = r.done, r.names
    text = {
        "tag_add": lambda: tn("Tags added to {n} item", "Tags added to {n} items", done),
        "tag_remove": lambda: tn("Tags removed from {n} item", "Tags removed from {n} items", done),
        "person_add": lambda: tn("{name} added to {n} item", "{name} added to {n} items", done, name=names),
        "person_remove": lambda: tn("{name} removed from {n} item", "{name} removed from {n} items", done, name=names),
        "ai": lambda: tn("Queued AI processing for {n} item", "Queued AI processing for {n} items", done) if done
                      else t("Nothing to queue: no AI model is assigned, or every item is already queued"),
        "delete": lambda: tn("Deleted {n} item", "Deleted {n} items", done),
    }[action]()
    if r.gone:
        text += ". " + tn("{n} item was not found", "{n} items were not found", r.gone)
    return flash_redirect(back, text, undo=r.undo)


@app.post("/undo/{token}", dependencies=[Depends(web_auth)])
def undo_delete(token: str):
    n = trash.restore(token)
    if not n:
        return flash_redirect("/", t("Too late: this can no longer be undone"), "error")
    return flash_redirect("/", tn("Brought back {n} item", "Brought back {n} items", n))


@app.post("/items/{item_id}/edit", dependencies=[Depends(web_auth)])
def item_edit(item_id: int, title: str = Form(""), description: str = Form(""), tags: str = Form(""), artist: str | None = Form(None),
              subtype: str | None = Form(None), original_title: str | None = Form(None)):
    item = item_or_404(item_id)
    with db.tx() as c:
        if title.strip() != item["title"]:
            c.execute("UPDATE items SET title=?, title_locked=1 WHERE id=?", (title.strip()[:120], item_id))
        c.execute("UPDATE items SET description=?, updated_at=? WHERE id=?", (description.strip()[:2000], time.time(), item_id))
        db.set_user_tags(c, item_id, _parse_tags(tags))
        if item["kind"] == "album" and artist is not None:
            c.execute("UPDATE albums SET artist=? WHERE item_id=?", (artist.strip()[:120], item_id))
            db.reindex(c, item_id)
        if item["kind"] == "movie" and subtype is not None:
            movies.update(c, item_id, subtype, original_title or "")
    return RedirectResponse(f"/items/{item_id}", status_code=303)


@app.post("/items/{item_id}/ai-tags/keep", dependencies=[Depends(web_auth)])
def item_keep_ai_tags(item_id: int, tag: str = Form("")):
    """Promote one AI tag (or all of them) to the user's own tags."""
    item_or_404(item_id)
    with db.tx() as c:
        db.keep_ai_tags(c, item_id, tag)
    return RedirectResponse(f"/items/{item_id}", status_code=303)


@app.post("/items/{item_id}/ai-tags/remove", dependencies=[Depends(web_auth)])
def item_remove_ai_tags(item_id: int, tag: str = Form("")):
    """Remove one AI tag (or all of them); the AI will not suggest a removed tag again for this item."""
    item_or_404(item_id)
    with db.tx() as c:
        db.dismiss_ai_tags(c, item_id, tag)
    return RedirectResponse(f"/items/{item_id}", status_code=303)


@app.post("/items/{item_id}/reprocess", dependencies=[Depends(web_auth)])
def item_reprocess(item_id: int, step: str = Form("")):
    """Run the AI steps again: both (the default), or only "transcribe" or only "describe"."""
    item_or_404(item_id)
    with db.tx() as c:
        pipeline.plan_jobs(c, item_id, step if step in ("transcribe", "describe") else "")
    return RedirectResponse(f"/items/{item_id}", status_code=303)


@app.post("/items/{item_id}/delete", dependencies=[Depends(web_auth)])
def item_delete(item_id: int, next: str = Form("/")):
    token = trash.delete([item_or_404(item_id)])             # kept for a minute: the message after it has an Undo button
    return flash_redirect(shares.safe_next(next, "/"), t("Item deleted"), undo=token)


@app.get("/items/{item_id}/trim", dependencies=[Depends(web_auth)])
def trim_page(request: Request, item_id: int):
    item = item_or_404(item_id)
    if item["kind"] not in trimming.KINDS:
        raise HTTPException(404, "only clips and sounds can be cut")
    return render(request, "item_trim.html", item=item)


@app.post("/items/{item_id}/trim", dependencies=[Depends(web_auth)])
def trim_save(item_id: int, start: float = Form(...), end: float = Form(...), replace: str = Form("")):
    item = item_or_404(item_id)
    job_id, problem = trimming.queue(item, start, end, bool(replace))
    if problem:
        return flash_redirect(f"/items/{item_id}", t(problem), "error")
    return flash_redirect(f"/items/{item_id}", t("Cutting in the background. The cut clip shows up in the library when it is done"))


@app.post("/api/v1/items/{item_id}/trim", dependencies=[Depends(api_auth)], status_code=202)
async def api_trim(item_id: int, request: Request):
    """{"start": seconds, "end": seconds, "replace": false}: cut a clip or sound down to that part, as a new item that keeps the title
    (plus "(cut)"), description, tags and people. With replace the original is deleted when the cut is made (it can still be brought
    back for a minute, in the web app). Answers {"job_id"}; the job's `payload` carries `result`, the new item's id, when it is done."""
    item = item_or_404(item_id)
    body = await json_body(request)
    try:
        start, end = float(body["start"]), float(body["end"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(422, "send numbers for start and end (seconds)") from None
    job_id, problem = trimming.queue(item, start, end, body.get("replace") is True)
    if problem:
        raise HTTPException(422, t(problem))
    return {"job_id": job_id}


@app.post("/items/{item_id}/convert", dependencies=[Depends(web_auth)])
def item_convert(item_id: int):
    """Queue the browser-friendly copy of a video or movie (it can take as long as the film itself)."""
    item = item_or_404(item_id)
    back = f"/items/{item_id}"
    if item["kind"] not in ("video", "movie"):
        return flash_redirect(back, t("Only videos and movies can be converted"), "error")
    if pipeline.web_path(item).exists():
        return flash_redirect(back, t("There is a browser-friendly copy already"), "error")
    with db.tx() as c:
        if not c.execute("SELECT 1 FROM jobs WHERE item_id=? AND type='convert' AND status IN ('queued','running')", (item_id,)).fetchone():
            db.enqueue(c, "convert", item_id)
    return flash_redirect(back, t("Making a browser-friendly copy in the background. It can take as long as the film itself"))


@app.post("/items/{item_id}/convert/delete", dependencies=[Depends(web_auth)])
def item_convert_delete(item_id: int):
    item = item_or_404(item_id)
    pipeline.web_path(item).unlink(missing_ok=True)
    return flash_redirect(f"/items/{item_id}", t("The browser-friendly copy was removed. The original is untouched"))


@app.get("/jobs", dependencies=[Depends(web_auth)])
def jobs_page(request: Request):
    rows = _jobs(100)
    return render(request, "jobs.html", jobs=rows, cancellable=pipeline.CANCELLABLE)


@app.get("/jobs/{job_id}/status", dependencies=[Depends(web_auth)])
def job_status(job_id: int):
    """Where one job stands, for the progress bar that follows a link download."""
    with db.tx() as c:
        row = c.execute("SELECT status, progress, error, item_id, attempts FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "job not found")
    return JSONResponse({"status": row["status"], "progress": row["progress"], "item_id": row["item_id"],
                         "attempts": row["attempts"], "error": (row["error"] or "")[:400]}, headers={"Cache-Control": "no-store"})


@app.post("/jobs/retry-failed", dependencies=[Depends(web_auth)])
def jobs_retry():
    db.retry_failed_jobs()
    return RedirectResponse("/jobs", status_code=303)


@app.post("/jobs/delete-failed", dependencies=[Depends(web_auth)])
def jobs_delete_failed():
    """Clear every failed job from the list (nothing is retried and no item is touched)."""
    n = db.delete_failed_jobs()
    return flash_redirect("/jobs", t("Deleted {n} failed job(s)", n=n) if n else t("There were no failed jobs"))


@app.post("/jobs/{job_id}/cancel", dependencies=[Depends(web_auth)])
def job_cancel(job_id: int):
    if pipeline.cancel_job(job_id):
        return flash_redirect("/jobs", t("Job cancelled"))
    return flash_redirect("/jobs", t("That job can't be cancelled any more"), "error")


@app.post("/jobs/{job_id}/delete", dependencies=[Depends(web_auth)])
def job_delete(job_id: int):
    if db.delete_failed_jobs(job_id):
        return flash_redirect("/jobs", t("Job deleted"))
    return flash_redirect("/jobs", t("That job can't be deleted: only failed jobs can be removed"), "error")


@app.post("/jobs/{job_id}/retry", dependencies=[Depends(web_auth)])
def job_retry(job_id: int, next: str = Form("/jobs")):
    """Run one failed job again, from the jobs list or from an item page."""
    back = shares.safe_next(next, "/jobs")
    if db.retry_job(job_id):
        return flash_redirect(back, t("Job queued again"))
    return flash_redirect(back, t("That job can't be retried: it isn't in a failed state any more"), "error")
