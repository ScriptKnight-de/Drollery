"""Share links: public, optionally expiring URLs to a single item."""
from __future__ import annotations

import os
import re
import time
from urllib.parse import quote

from fastapi import Request

from . import accounts, db, security
from .i18n import N_, t, tn

PRESETS = {"never": None, "1h": 3600, "1d": 86400, "7d": 7 * 86400, "30d": 30 * 86400}
PRESET_LABELS = [("never", N_("Never expires")), ("1h", N_("1 hour")), ("1d", N_("24 hours")), ("7d", N_("7 days")), ("30d", N_("30 days")), ("custom", N_("Custom…"))]
UNITS = {"minutes": 60, "hours": 3600, "days": 86400}
MAX_SECONDS = 365 * 86400
MIN_SECONDS = 60


def expiry_seconds(preset: str, amount: int = 0, unit: str = "hours") -> tuple[int | None, str]:
    """Translate the form into seconds from now. Returns (seconds or None for permanent, error message or '')."""
    if preset in PRESETS:
        return PRESETS[preset], ""
    if preset == "custom":
        if unit not in UNITS or amount < 1:
            return None, t("Enter how long the link should work")
        seconds = amount * UNITS[unit]
        if seconds < MIN_SECONDS or seconds > MAX_SECONDS:
            return None, t("A link can last between 1 minute and 1 year")
        return seconds, ""
    return None, t("Choose how long the link should work")


def humanize(seconds: float) -> str:
    seconds = int(seconds)
    if seconds >= 86400:
        return tn("{n} day", "{n} days", seconds // 86400)
    if seconds >= 3600:
        return tn("{n} hour", "{n} hours", seconds // 3600)
    if seconds >= 60:
        return tn("{n} minute", "{n} minutes", seconds // 60)
    return t("under a minute")


def state(share: dict, now: float | None = None) -> dict:
    """{kind: permanent|active|expired|revoked, text}."""
    now = now if now is not None else time.time()
    if share["revoked_at"]:
        return {"kind": "revoked", "text": t("Revoked")}
    if share["expires_at"] is None:
        return {"kind": "permanent", "text": t("Permanent")}
    if share["expires_at"] <= now:
        return {"kind": "expired", "text": t("Expired")}
    return {"kind": "active", "text": t("Expires in {when}", when=humanize(share["expires_at"] - now))}


def create(item_id: int, user_id: int | None, expires_in: int | None, label: str = "", track_id: int | None = None) -> dict:
    """track_id is for albums: None shares the whole album, an id shares only that track."""
    token = security.new_token(24)
    now = time.time()
    with db.tx() as c:
        cur = c.execute("INSERT INTO shares(token,item_id,track_id,label,created_by,created_at,expires_at) VALUES (?,?,?,?,?,?,?)",
                        (token, item_id, track_id, label.strip()[:80], user_id, now, now + expires_in if expires_in else None))
        row = c.execute("SELECT * FROM shares WHERE id=?", (cur.lastrowid,)).fetchone()
    return decorate(dict(row))


def decorate(share: dict) -> dict:
    share["state"] = state(share)
    return share


def for_item(item_id: int) -> list[dict]:
    with db.tx() as c:
        rows = c.execute("SELECT shares.*, tracks.title AS track_title FROM shares LEFT JOIN tracks ON tracks.id = shares.track_id "
                         "WHERE shares.item_id=? ORDER BY shares.id DESC", (item_id,)).fetchall()
    return [decorate(dict(r)) for r in rows]


def all_shares() -> list[dict]:
    with db.tx() as c:
        rows = c.execute("SELECT shares.*, items.title AS item_title, items.kind AS item_kind, tracks.title AS track_title FROM shares "
                         "JOIN items ON items.id = shares.item_id LEFT JOIN tracks ON tracks.id = shares.track_id "
                         "ORDER BY shares.id DESC").fetchall()
    return [decorate(dict(r)) for r in rows]


def get(share_id: int) -> dict | None:
    with db.tx() as c:
        row = c.execute("SELECT * FROM shares WHERE id=?", (share_id,)).fetchone()
    return decorate(dict(row)) if row else None


def lookup(token: str) -> tuple[dict | None, dict | None]:
    """(share, item) for a token, whatever its state; (None, None) if unknown."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,64}", token or ""):
        return None, None
    with db.tx() as c:
        row = c.execute("SELECT * FROM shares WHERE token=?", (token,)).fetchone()
        if row is None:
            return None, None
        item = db.get_item(c, row["item_id"])
    return decorate(dict(row)), item


def is_open(share: dict) -> bool:
    return share["state"]["kind"] in ("permanent", "active")


def count_view(share_id: int) -> None:
    with db.tx() as c:
        c.execute("UPDATE shares SET views=views+1, last_viewed_at=? WHERE id=?", (time.time(), share_id))


def revoke(share_id: int) -> bool:
    with db.tx() as c:
        return c.execute("UPDATE shares SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (time.time(), share_id)).rowcount > 0


def delete(share_id: int) -> bool:
    with db.tx() as c:
        return c.execute("DELETE FROM shares WHERE id=?", (share_id,)).rowcount > 0


def purge_inactive() -> int:
    """Delete shares that are expired or revoked."""
    with db.tx() as c:
        return c.execute("DELETE FROM shares WHERE revoked_at IS NOT NULL OR (expires_at IS NOT NULL AND expires_at <= ?)", (time.time(),)).rowcount


# --------------------------------------------------------------- URLs

def public_base(request: Request) -> str:
    """Address used inside share links: DROLLERY_PUBLIC_URL, else the Settings value, else how you are browsing now."""
    explicit = os.environ.get("DROLLERY_PUBLIC_URL", "").strip() or (accounts.get_setting("public_url") or "")
    return (explicit or str(request.base_url)).rstrip("/")


def file_slug(item: dict) -> str:
    base = re.sub(r"[^A-Za-z0-9]+", "-", (item.get("title") or "file").lower()).strip("-")[:60] or "file"
    return f"{base}{item['ext']}"


def urls(request: Request, share: dict, item: dict) -> dict:
    base = public_base(request)
    tok = share["token"]
    if item["kind"] == "album":        # no single file: a track share links the track itself, a whole-album share links a ZIP
        raw = f"{base}/s/{tok}/track/{share['track_id']}" if share.get("track_id") else f"{base}/s/{tok}/download"
    else:
        raw = f"{base}/s/{tok}/raw/{file_slug(item)}"
    return {"page": f"{base}/s/{tok}", "raw": raw, "thumb": f"{base}/s/{tok}/thumb"}


# Messengers and sites with a "share this link" address. Nothing is sent from this server: the button only opens the app or
# site with the text and the link filled in, and the person chooses who gets it. The preview (picture, title) is shown by the
# messenger itself, from the Open Graph tags of the share page. Signal has no such address: the "Share..." button of a phone
# (see sharepanel.js) reaches it, and so does a copied link.
SEND_TO = [
    ("whatsapp", "WhatsApp", "https://wa.me/?text={text}"),
    ("telegram", "Telegram", "https://t.me/share/url?url={url}&text={title}"),
    ("threema", "Threema", "https://threema.id/compose?text={text}"),
    ("facebook", "Facebook", "https://www.facebook.com/sharer/sharer.php?u={url}"),
    ("x", "X", "https://twitter.com/intent/tweet?url={url}&text={title}"),
    ("sms", N_("SMS"), "sms:?&body={text}"),
    ("email", N_("Email"), "mailto:?subject={title}&body={text}"),
]


def send_links(url: str, title: str) -> list[dict]:
    """The "send to" buttons of one share link: key, label and the address that opens that app with the link filled in."""
    q = {"url": quote(url, safe=""), "title": quote(title, safe=""), "text": quote(f"{title}\n{url}" if title else url, safe="")}
    return [{"key": k, "label": label, "href": tpl.format(**q)} for k, label, tpl in SEND_TO]


# Programs that fetch a link to draw its preview card. They are not people looking at the item, so they are not counted as views.
PREVIEW_BOTS = ("whatsapp", "telegrambot", "facebookexternalhit", "facebot", "twitterbot", "slackbot", "discordbot", "skypeuripreview",
                "linkedinbot", "threema", "signal", "mastodon", "synapse", "matrix", "bingpreview", "googlebot", "applebot", "embedly",
                "pinterest", "redditbot", "vkshare", "iframely")


def is_preview_bot(user_agent: str) -> bool:
    ua = (user_agent or "").lower()
    return any(b in ua for b in PREVIEW_BOTS)


MB = 1024 * 1024
FILE_LIMIT_SETTING, PREVIEW_LIMIT_SETTING = "share_file_max_mb", "share_preview_max_mb"
FILE_LIMIT_DEFAULT, FILE_LIMIT_RANGE = 64, (1, 2048)          # the "Send the file itself" button
PREVIEW_LIMIT_DEFAULT, PREVIEW_LIMIT_RANGE = 8, (1, 50)       # an animated GIF as the preview picture of its share page


def limit_mb(setting: str, default: int, bounds: tuple[int, int]) -> int:
    raw = accounts.get_setting(setting) or ""
    return min(max(int(raw), bounds[0]), bounds[1]) if raw.isdigit() else default


def file_limit_mb() -> int:
    return limit_mb(FILE_LIMIT_SETTING, FILE_LIMIT_DEFAULT, FILE_LIMIT_RANGE)


def preview_limit_mb() -> int:
    return limit_mb(PREVIEW_LIMIT_SETTING, PREVIEW_LIMIT_DEFAULT, PREVIEW_LIMIT_RANGE)


def is_local_address(base: str) -> bool:
    """Is this a link only the home network can open (localhost, a private address, a name without a dot)? Then a messenger's
    servers cannot fetch the preview either."""
    host = re.sub(r"^https?://", "", base).split("/")[0].rsplit(":", 1)[0].lower()
    if host in ("localhost", "") or "." not in host or host.endswith((".local", ".lan", ".home", ".internal")):
        return True
    m = re.fullmatch(r"(\d+)\.(\d+)\.\d+\.\d+", host)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        return a in (10, 127) or (a == 192 and b == 168) or (a == 172 and 16 <= b <= 31) or (a == 169 and b == 254)
    return False


def valid_public_url(value: str) -> bool:
    return bool(re.fullmatch(r"https?://[A-Za-z0-9.\-]+(:\d{1,5})?(/[A-Za-z0-9._~\-/]*)?", value))


def safe_next(value: str, default: str) -> str:
    """Only same-site paths, so a crafted form can't redirect somewhere else."""
    return value if value.startswith("/") and not value.startswith("//") and "\\" not in value else default


share_throttle = security.Throttle(limit=60, window=900)     # unknown-token requests per IP
