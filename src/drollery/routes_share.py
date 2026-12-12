"""Sharing: public pages and files behind unguessable links, plus the owner's tools to create, list and revoke them."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from . import accounts, albums, db, movies, pipeline, shares
from .deps import api_auth, client_ip, item_or_404, web_auth
from .i18n import t, tn
from .web import flash_redirect, render, zip_response

public = APIRouter()
manage = APIRouter(dependencies=[Depends(web_auth)])
api = APIRouter(prefix="/api/v1", dependencies=[Depends(api_auth)])

PAGE_HEADERS = {"X-Robots-Tag": "noindex, nofollow, noarchive", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store"}
# Shared files are served from the same origin as the admin UI, so they are sandboxed: even a hostile file can't run script.
FILE_HEADERS = {"X-Robots-Tag": "noindex, nofollow, noarchive", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox; default-src 'none'; img-src 'self'; media-src 'self'", "Cache-Control": "private, max-age=300"}


# ---------------------------------------------------------------- public

def _resolve(request: Request, token: str) -> tuple[dict, dict]:
    ip = client_ip(request)
    if shares.share_throttle.blocked(ip):
        raise HTTPException(429, "Too many requests")
    share, item = shares.lookup(token)
    if share is None or item is None:
        shares.share_throttle.fail(ip)
        raise HTTPException(404, "Not found")
    return share, item


def _gone(request: Request, share: dict):
    resp = render(request, "share_gone.html", status_code=410, share=share)
    resp.headers.update(PAGE_HEADERS)
    return resp


@public.api_route("/s/{token}", methods=["GET", "HEAD"])
def share_page(request: Request, token: str):
    share, item = _resolve(request, token)
    if not shares.is_open(share):
        return _gone(request, share)
    if request.method == "GET" and not shares.is_preview_bot(request.headers.get("user-agent", "")):
        shares.count_view(share["id"])
    if item["kind"] == "album":
        with db.tx() as c:
            tracks, album = albums.tracks_of(c, item["id"]), albums.get(c, item["id"])
        track = next((x for x in tracks if x["id"] == share["track_id"]), None) if share["track_id"] else None
        if share["track_id"] and track is None:
            raise HTTPException(404, "Not found")
        resp = render(request, "share_album.html", share=share, item=item, album=album, track=track, tracks=[track] if track else tracks,
                      urls=shares.urls(request, share, item))
    else:
        movie = None
        if item["kind"] == "movie":
            with db.tx() as c:
                movie = movies.get(c, item["id"])
        resp = render(request, "share.html", share=share, item=item, movie=movie, subtypes=movies.SUBTYPES,
                      preview=bool(item["has_thumb"] or (item["kind"] in ("video", "movie") and item["has_card"])), urls=shares.urls(request, share, item),
                      animated=animated_preview(request, item),
                      slug=shares.file_slug(item))
    resp.headers.update(PAGE_HEADERS)
    return resp


def _counts_as_view(request: Request, token: str) -> bool:
    rng = request.headers.get("range", "")
    from_our_page = f"/s/{token}" in request.headers.get("referer", "")
    return request.method == "GET" and (not rng or rng.startswith("bytes=0-")) and not from_our_page and not shares.is_preview_bot(request.headers.get("user-agent", ""))


@public.api_route("/s/{token}/track/{track_id}", methods=["GET", "HEAD"])
def share_track(request: Request, token: str, track_id: int, download: int = 0):
    """One track of a shared album. A share of a single track serves only that track."""
    share, item = _resolve(request, token)
    if not shares.is_open(share):
        raise HTTPException(410, "This link has expired or was revoked")
    if item["kind"] != "album" or (share["track_id"] and share["track_id"] != track_id):
        raise HTTPException(404, "Not found")
    with db.tx() as c:
        row = c.execute("SELECT * FROM tracks WHERE id=? AND item_id=?", (track_id, item["id"])).fetchone()
    path = albums.track_path(item, dict(row)) if row else None
    if row is None or not path.exists():
        raise HTTPException(404, "Not found")
    if _counts_as_view(request, token):
        shares.count_view(share["id"])
    resp = FileResponse(path, media_type=row["mime"], filename=row["original_name"] or "track",
                        content_disposition_type="attachment" if download else "inline")
    resp.headers.update(FILE_HEADERS)
    return resp


@public.api_route("/s/{token}/download", methods=["GET", "HEAD"])
def share_download(request: Request, token: str):
    """The whole shared album as a ZIP (only for a share of the whole album)."""
    share, item = _resolve(request, token)
    if not shares.is_open(share):
        raise HTTPException(410, "This link has expired or was revoked")
    if item["kind"] != "album" or share["track_id"]:
        raise HTTPException(404, "Not found")
    with db.tx() as c:
        tracks = albums.tracks_of(c, item["id"])
    if _counts_as_view(request, token):
        shares.count_view(share["id"])
    resp = zip_response(item, tracks)
    resp.headers.update(FILE_HEADERS)
    return resp


@public.api_route("/s/{token}/raw/{name}", methods=["GET", "HEAD"])
def share_raw(request: Request, token: str, name: str, download: int = 0):
    share, item = _resolve(request, token)
    if not shares.is_open(share):
        raise HTTPException(410, "This link has expired or was revoked")
    path, mime = pipeline.media_path(item), item["mime"]
    if not download and item["kind"] in ("video", "movie") and pipeline.web_path(item).exists():
        path, mime = pipeline.web_path(item), "video/mp4"      # played in the browser: the browser-friendly copy; a download is the original
    if not path.exists():
        raise HTTPException(404, "File missing")
    if _counts_as_view(request, token):
        shares.count_view(share["id"])                    # a direct hit (embed, chat preview, download); not the page's own <img>
    resp = FileResponse(path, media_type=mime, filename=item["original_name"] or shares.file_slug(item),
                        content_disposition_type="attachment" if download else "inline")
    resp.headers.update(FILE_HEADERS)
    return resp


@public.api_route("/s/{token}/thumb", methods=["GET", "HEAD"])
def share_thumb(request: Request, token: str):
    share, item = _resolve(request, token)
    if not shares.is_open(share):
        raise HTTPException(410, "This link has expired or was revoked")
    path = pipeline.thumb_path(item)
    if item["kind"] in ("video", "movie") and item["has_card"] and pipeline.card_path(item).exists():
        path = pipeline.card_path(item)                    # the card image the owner chose is the better preview of a clip or a movie
    elif not item["has_thumb"] or not path.exists():
        raise HTTPException(404, "No preview")
    resp = FileResponse(path, media_type="image/jpeg")
    resp.headers.update(FILE_HEADERS)
    return resp


# --------------------------------------------------------- owner (web UI)

# Size limits (Settings > Shares): a messenger may refuse or squeeze a bigger file, so the button is not offered above the first,
# and a GIF above the second is not offered as an animated preview.
# Chat apps that play an animated picture straight from a link preview. WhatsApp, Signal and Facebook only draw a still from a
# link, and WhatsApp drops a preview picture over about 300 KB, so they keep getting the small JPEG.
ANIMATED_PREVIEW_BOTS = ("discordbot", "telegrambot", "twitterbot", "slackbot", "mastodon")


def animated_preview(request: Request, item: dict) -> bool:
    ua = request.headers.get("user-agent", "").lower()
    return item["kind"] == "gif" and 0 < item["size"] <= shares.preview_limit_mb() * shares.MB and any(b in ua for b in ANIMATED_PREVIEW_BOTS)


def _sendable_files(item: dict, limit: int) -> list[dict]:
    """What "Send the file itself" can hand to a messenger: the item's own file, or for an album each track on its own.
    Files over the limit are left out (those are what a link is for)."""
    if item["kind"] != "album":
        if not 0 < item["size"] <= limit:
            return []
        return [{"src": f"/media/{item['id']}", "name": shares.file_slug(item), "title": item["title"], "label": item["title"]}]
    with db.tx() as c:
        tracks = albums.tracks_of(c, item["id"])
    return [{"src": f"/albums/{item['id']}/track/{tr['id']}", "name": shares.file_slug({"title": tr["title"], "ext": Path(tr["filename"]).suffix}),
             "title": tr["title"], "label": f"{tr['position']}. {tr['title']}"} for tr in tracks if 0 < tr["size"] <= limit]


def share_context(request: Request, item: dict) -> dict:
    items_shares = shares.for_item(item["id"])
    for sh in items_shares:
        sh["urls"] = shares.urls(request, sh, item)
        sh["send"] = shares.send_links(sh["urls"]["page"], sh.get("track_title") or item["title"])
    base = shares.public_base(request)
    limit = shares.file_limit_mb() * shares.MB
    files = _sendable_files(item, limit)
    return {"file_share": bool(files), "send_files": files, "file_share_max": limit,
            "shares": items_shares, "share_presets": shares.PRESET_LABELS, "public_base": base, "preview_reachable": base.startswith("https://") and not shares.is_local_address(base)}


def _track_in_album(item_id: int, raw) -> int | None:
    try:
        tid = int(str(raw).strip())
    except ValueError:
        return None
    with db.tx() as c:
        row = c.execute("SELECT id FROM tracks WHERE id=? AND item_id=?", (tid, item_id)).fetchone()
    return row["id"] if row else None


@manage.post("/items/{item_id}/shares")
def create_share(request: Request, item_id: int, preset: str = Form("7d"), amount: int = Form(0), unit: str = Form("hours"),
                 label: str = Form(""), next: str = Form(""), track: str = Form("")):
    back = shares.safe_next(next, f"/items/{item_id}")
    with db.tx() as c:
        found = db.get_item(c, item_id)
        if found is None:
            raise HTTPException(404, "item not found")
    track_id = None
    if found["kind"] == "album" and track.strip():             # an album can be shared whole (no track) or one track at a time
        track_id = _track_in_album(item_id, track)
        if track_id is None:
            return flash_redirect(back + "#share", t("That track does not exist"), "error")
    seconds, err = shares.expiry_seconds(preset, amount, unit)
    if err:
        return flash_redirect(back + "#share", err, "error")
    shares.create(item_id, request.state.user["id"], seconds, label, track_id)
    return flash_redirect(back + "#share", t("Link created. Copy it below") if seconds else t("Permanent link created. Copy it below"))


@manage.post("/shares/{share_id}/revoke")
def revoke_share(share_id: int, next: str = Form("/settings/shares")):
    share = shares.get(share_id)
    shares.revoke(share_id)
    return flash_redirect(shares.safe_next(next, "/settings/shares") + ("#share" if share and f"/items/{share['item_id']}" in next else ""), t("Link revoked. It no longer works"))


@manage.post("/shares/{share_id}/delete")
def delete_share(share_id: int, next: str = Form("/settings/shares")):
    share = shares.get(share_id)
    shares.delete(share_id)
    return flash_redirect(shares.safe_next(next, "/settings/shares") + ("#share" if share and f"/items/{share['item_id']}" in next else ""), t("Link removed"))


@manage.get("/settings/shares")
def shares_page(request: Request):
    rows = shares.all_shares()
    with db.tx() as c:
        items = {r["id"]: db.get_item(c, r["id"]) for r in c.execute("SELECT id FROM items WHERE id IN (SELECT item_id FROM shares)")}
    for sh in rows:
        sh["urls"] = shares.urls(request, sh, items[sh["item_id"]])
    return render(request, "settings_shares.html", tab="shares", rows=rows, public_url=accounts.get_setting("public_url") or "",
                  env_public=bool(__import__("os").environ.get("DROLLERY_PUBLIC_URL")), public_base=shares.public_base(request),
                  file_mb=accounts.get_setting(shares.FILE_LIMIT_SETTING) or "", preview_mb=accounts.get_setting(shares.PREVIEW_LIMIT_SETTING) or "",
                  file_default=shares.FILE_LIMIT_DEFAULT, preview_default=shares.PREVIEW_LIMIT_DEFAULT, file_range=shares.FILE_LIMIT_RANGE, preview_range=shares.PREVIEW_LIMIT_RANGE)


@manage.post("/settings/shares/public-url")
def set_public_url(request: Request, public_url: str = Form("")):
    value = public_url.strip().rstrip("/")
    if value and not shares.valid_public_url(value):
        return flash_redirect("/settings/shares", t("Enter an address like https://memes.example.org (no spaces)"), "error")
    accounts.set_setting("public_url", value or None)
    return flash_redirect("/settings/shares", t("Public address saved") if value else t("Public address cleared; links use the address you browse with"))


@manage.post("/settings/shares/limits")
def set_limits(file_mb: str = Form(""), preview_mb: str = Form("")):
    """How big a file may be for the "Send the file itself" button and for an animated GIF preview. Empty = the default."""
    for setting, raw, bounds in ((shares.FILE_LIMIT_SETTING, file_mb, shares.FILE_LIMIT_RANGE), (shares.PREVIEW_LIMIT_SETTING, preview_mb, shares.PREVIEW_LIMIT_RANGE)):
        raw = raw.strip()
        if raw and not (raw.isdigit() and bounds[0] <= int(raw) <= bounds[1]):
            return flash_redirect("/settings/shares", t("Enter a whole number of megabytes between {low} and {high}", low=bounds[0], high=bounds[1]), "error")
    for setting, raw in ((shares.FILE_LIMIT_SETTING, file_mb), (shares.PREVIEW_LIMIT_SETTING, preview_mb)):
        accounts.set_setting(setting, raw.strip() or None)
    return flash_redirect("/settings/shares", t("Size limits saved"))


@manage.post("/settings/shares/purge")
def purge(request: Request):
    n = shares.purge_inactive()
    return flash_redirect("/settings/shares", tn("Removed {n} expired or revoked link", "Removed {n} expired or revoked links", n))


# ---------------------------------------------------------------- API

def _share_json(request: Request, share: dict, item: dict) -> dict:
    u = shares.urls(request, share, item)
    return {"id": share["id"], "item_id": share["item_id"], "track_id": share.get("track_id"), "track_title": share.get("track_title"), "label": share["label"], "url": u["page"], "file_url": u["raw"],
            "created_at": share["created_at"], "expires_at": share["expires_at"], "permanent": share["expires_at"] is None,
            "status": share["state"]["kind"], "views": share["views"]}


@api.get("/items/{item_id}/shares")
def api_list_shares(request: Request, item_id: int):
    item = item_or_404(item_id)
    return {"shares": [_share_json(request, s, item) for s in shares.for_item(item_id)]}


@api.post("/items/{item_id}/shares", status_code=201)
async def api_create_share(request: Request, item_id: int):
    """Body: {"expires_in": seconds or null for a permanent link, "label": "optional", "track_id": for an album: one track, else the whole album}."""
    item = item_or_404(item_id)
    body = await request.json() if request.headers.get("content-length", "0") != "0" else {}
    expires_in = body.get("expires_in")
    if expires_in is not None:
        if not isinstance(expires_in, int) or isinstance(expires_in, bool) or not shares.MIN_SECONDS <= expires_in <= shares.MAX_SECONDS:
            raise HTTPException(422, "expires_in must be a number of seconds between 60 and 31536000, or null for a permanent link")
    track_id = None
    if body.get("track_id") is not None:
        if item["kind"] != "album" or isinstance(body["track_id"], bool):
            raise HTTPException(422, "track_id is only for albums")
        track_id = _track_in_album(item_id, body["track_id"])
        if track_id is None:
            raise HTTPException(422, "that track is not in this album")
    share = shares.create(item_id, request.state.user["id"], expires_in, str(body.get("label", "")), track_id)
    return JSONResponse(_share_json(request, share, item), status_code=201)


@api.delete("/shares/{share_id}", status_code=204)
def api_delete_share(share_id: int):
    if not shares.delete(share_id):
        raise HTTPException(404, "share not found")
