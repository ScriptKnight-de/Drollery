"""Settings pages: profile, security (password, 2FA, sessions), API keys and AI models."""
from __future__ import annotations

import re
import time
from datetime import timedelta

import anyio.to_thread
import segno
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse

from . import access, autobackup, __version__, accounts, aisettings, backup, cookies, db, duplicates, i18n, imdb, pipeline, restore, security, timezones
from .config import get_settings
from .deps import web_auth
from .i18n import t, tn
from .routes_auth import USERNAME_RE
from .web import flash_redirect, render

router = APIRouter(prefix="/settings", dependencies=[Depends(web_auth)])


def _user(request: Request) -> dict:
    return request.state.user


def _fresh(request: Request) -> dict:
    return accounts.get_user(_user(request)["id"]) | {"_session_hash": _user(request).get("_session_hash", "")}


@router.get("")
def index():
    return RedirectResponse("/settings/profile", status_code=303)


# ---------------------------------------------------------------- profile

def _zone_context() -> dict:
    return {"zones": timezones.names(), "zone": timezones.chosen(), "server_zone": time.strftime("%Z") or "UTC",
            "zone_now": timezones.now().strftime("%H:%M")}


@router.post("/timezone")                  # admins only: every page and the backup schedule follow it (see access.py)
def timezone_save(timezone: str = Form("")):
    if not timezones.choose(timezone):
        return flash_redirect("/settings/profile", t("That time zone does not exist"), "error")
    return flash_redirect("/settings/profile", t("Time zone saved"))

@router.get("/profile")
def profile(request: Request):
    return render(request, "settings_profile.html", tab="profile", me=_fresh(request), languages=i18n.languages(), **_zone_context())


@router.post("/profile")
def profile_save(request: Request, email: str = Form(""), language: str = Form("")):
    language = i18n.normalize(language)                       # "" = follow the browser
    request.state.user["language"] = language                 # the page that answers (even an error) already speaks it
    i18n.set_language(language or i18n.from_accept_language(request.headers.get("accept-language", "")))
    if email.strip() and ("@" not in email or " " in email.strip()):
        return render(request, "settings_profile.html", status_code=422, tab="profile", languages=i18n.languages(), **_zone_context(),
                      me=_fresh(request) | {"email": email, "language": language}, error=t("That email address does not look right"))
    accounts.update_profile(_user(request)["id"], email)
    accounts.set_language(_user(request)["id"], language)
    resp = flash_redirect("/settings/profile", "Profile saved")
    resp.set_cookie(i18n.COOKIE, language, max_age=365 * 86400, samesite="lax") if language else resp.delete_cookie(i18n.COOKIE)
    return resp


# ------------------------------------------------------------------ users

def _users_page(request: Request, status: int = 200, **ctx):
    ctx.setdefault("form", {})
    return render(request, "settings_users.html", status_code=status, tab="users", users=accounts.list_users(), roles=access.ROLES,
                  role_labels=access.ROLE_LABELS, **ctx)


def _other_user(request: Request, user_id: int) -> dict:
    """Somebody else's account. Nobody changes or deletes their own here, so there is always an admin left."""
    other = accounts.get_user(user_id)
    if other is None:
        raise HTTPException(404, "user not found")
    if other["id"] == _user(request)["id"]:
        raise HTTPException(409, t("You cannot do this to your own account"))
    return other


@router.get("/users")
def users_page(request: Request):
    return _users_page(request)


@router.post("/users")
def user_add(request: Request, username: str = Form(""), password: str = Form(""), role: str = Form("editor")):
    form = {"username": username, "role": role}
    if not USERNAME_RE.match(username.strip()):
        return _users_page(request, 422, form=form, error=t("Username: 3 to 32 letters, digits, dots, dashes or underscores"))
    if role not in access.ROLES:
        return _users_page(request, 422, form=form, error=t("Choose a role"))
    problem = security.password_problem(password, username)
    if problem:
        return _users_page(request, 422, form=form, error=problem)
    if accounts.create_user(username, password, role) is None:
        return _users_page(request, 422, form=form, error=t("That username is taken"))
    return flash_redirect("/settings/users", t("User {name} added", name=username.strip()))


@router.post("/users/{user_id}/role")
def user_role(request: Request, user_id: int, role: str = Form("")):
    other = _other_user(request, user_id)
    if role not in access.ROLES:
        return _users_page(request, 422, error=t("Choose a role"))
    accounts.set_role(other["id"], role)
    return flash_redirect("/settings/users", t("Role saved"))


@router.post("/users/{user_id}/password")
def user_password(request: Request, user_id: int, password: str = Form("")):
    other = _other_user(request, user_id)
    problem = security.password_problem(password, other["username"])
    if problem:
        return _users_page(request, 422, error=problem)
    accounts.set_password(other["id"], password)
    accounts.delete_user_sessions(other["id"])
    return flash_redirect("/settings/users", t("New password set. {name} was signed out everywhere", name=other["username"]))


@router.post("/users/{user_id}/2fa-off")
def user_2fa_off(request: Request, user_id: int):
    accounts.disable_2fa(_other_user(request, user_id)["id"])
    return flash_redirect("/settings/users", t("Two-factor sign-in turned off"))


@router.post("/users/{user_id}/delete")
def user_delete(request: Request, user_id: int):
    other = _other_user(request, user_id)
    accounts.delete_user(other["id"])
    return flash_redirect("/settings/users", t("User {name} deleted", name=other["username"]))


# ------------------------------------------------------------- duplicates

@router.get("/duplicates")
def duplicates_page(request: Request):
    return render(request, "settings_duplicates.html", tab="duplicates", groups=duplicates.groups(), unchecked=duplicates.unchecked())


@router.post("/duplicates/scan")
def duplicates_scan():
    left = duplicates.scan()
    if left:
        return flash_redirect("/settings/duplicates", tn("Not finished: {n} item left. Press the button again", "Not finished: {n} items left. Press the button again", left))
    return flash_redirect("/settings/duplicates", t("All items have been checked"))


@router.post("/duplicates/ignore")
def duplicates_ignore(ids: str = Form("")):
    duplicates.ignore([int(x) for x in ids.split(",") if x.isdigit()][:200])
    return RedirectResponse("/settings/duplicates", status_code=303)


# ------------------------------------------------------------------ about

KOFI_URL = "https://ko-fi.com/scriptknight"
GITHUB_URL = "https://github.com/ScriptKnight-de"


@router.get("/about")
def about_page(request: Request):
    return render(request, "settings_about.html", tab="about", kofi_url=KOFI_URL, github_url=GITHUB_URL, version=__version__)


# ----------------------------------------------------------------- backup

def _auto_context() -> dict:
    cfg, st = autobackup.config(), autobackup.status()
    return {"auto": cfg, "auto_status": st, "auto_list": autobackup.listing(), "auto_dir": str(autobackup.folder()),
            "zone_time": timezones.now().strftime("%H:%M"), "zone_name": timezones.abbreviation(),
            "auto_due": autobackup.is_due(),
            "next_run": (autobackup.last_slot(timezones.now(), cfg["every"], cfg["hour"]) + timedelta(days=1 if cfg["every"] == "daily" else 7)).timestamp()}


@router.get("/backup")
def backup_page(request: Request):
    return render(request, "settings_backup.html", tab="backup", sizes=backup.sizes(), **_auto_context())


@router.post("/backup/auto")
def backup_auto_save(enabled: str = Form(""), every: str = Form("daily"), hour: str = Form("3"), kind: str = Form("metadata"), keep: str = Form("7")):
    try:
        autobackup.save(bool(enabled), every, int(hour) if hour.strip().isdigit() else 3, kind, int(keep) if keep.strip().isdigit() else 7)
    except autobackup.AutoBackupError as e:
        return flash_redirect("/settings/backup", t(str(e)), "error")
    return flash_redirect("/settings/backup", t("Automatic backup saved"))


@router.post("/backup/auto/run")
def backup_auto_run():
    if not autobackup.run_in_background():
        return flash_redirect("/settings/backup", t("A backup is already running"), "error")
    return flash_redirect("/settings/backup", t("The backup has started. It shows up in the list below when it is done"))


def _check_automatic_backup(name: str | None):
    """Unpack a backup of the folder into a scratch folder and check it the way a restore does, without touching the library. Without
    a name: the newest one."""
    if name is None:
        found = autobackup.listing()
        if not found:
            return flash_redirect("/settings/backup", t("There is no automatic backup to check yet"), "error")
        name = found[0]["name"]
    path = autobackup.path_of(name)
    if path is None:
        return flash_redirect("/settings/backup", t("That backup does not exist any more"), "error")
    try:
        with open(path, "rb") as f:
            summary = restore.restore(f, apply=False)
    except restore.RestoreError as e:
        return flash_redirect("/settings/backup", t("This backup cannot be restored: {why}", why=t(str(e))), "error")
    except OSError:
        return flash_redirect("/settings/backup", t("This backup could not be read"), "error")
    text = t("This backup is fine and can be restored. Items: {items}, people: {people}, accounts: {users}", items=summary.items, people=summary.people, users=summary.users)
    if "-full" in name and summary.no_file:
        return flash_redirect("/settings/backup", text + " · " + tn("{n} item has no file in it", "{n} items have no file in it", summary.no_file), "error")
    return flash_redirect("/settings/backup", text)


@router.post("/backup/auto/check")
def backup_auto_check_latest():
    return _check_automatic_backup(None)


@router.post("/backup/auto/{name}/check")
def backup_auto_check(name: str):
    return _check_automatic_backup(name)


@router.get("/backup/auto/{name}")
def backup_auto_download(name: str):
    path = autobackup.path_of(name)
    if path is None:
        raise HTTPException(404, "no such backup")
    return FileResponse(path, media_type="application/gzip", filename=name, content_disposition_type="attachment",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.post("/backup/auto/{name}/delete")
def backup_auto_delete(name: str):
    if not autobackup.delete(name):
        return flash_redirect("/settings/backup", t("That backup does not exist any more"), "error")
    return flash_redirect("/settings/backup", t("Backup deleted"))


async def _backup_body(kind: str):
    """An async body, so that a browser which goes away cancels it and the `finally` stops the writer at once (a plain
    generator is not closed reliably, which would leave the writer and its snapshot waiting)."""
    dl = backup.Download(kind)
    try:
        while (chunk := await anyio.to_thread.run_sync(dl.read, abandon_on_cancel=True)) is not None:
            yield chunk
    finally:
        dl.cancel()


@router.post("/backup/download")
def backup_download(kind: str = Form("full")):
    """Stream a .tgz of the metadata (database) or of everything (database and files). POST, so a link on another site
    cannot start a heavy download for a signed-in user."""
    if kind not in backup.KINDS:
        return flash_redirect("/settings/backup", t("Choose what to back up"), "error")
    return StreamingResponse(_backup_body(kind), media_type="application/gzip",
                             headers={"Content-Disposition": f'attachment; filename="{backup.filename(kind)}"', "Cache-Control": "no-store"})


# ----------------------------------------------------------- online lookup

OMDB_KEY = re.compile(r"^[A-Za-z0-9]{4,40}$")


@router.get("/lookup")
def lookup_page(request: Request):
    return render(request, "settings_lookup.html", tab="lookup", has_key=imdb.has_key(), has_tmdb=imdb.has_tmdb(), enabled=get_settings().metadata_lookup,
                  language_name=i18n.languages().get(i18n.current(), ""))


TMDB_KEY = re.compile(r"^[0-9a-f]{32}$")


@router.post("/lookup/tmdb")
def lookup_tmdb_save(tmdb_key: str = Form(""), remove: str = Form("")):
    """The TMDB key is write-only too: stored, never shown again, never put into a page, a log or an error."""
    if remove:
        accounts.set_setting(imdb.TMDB_KEY_SETTING, None)
        return flash_redirect("/settings/lookup", t("TMDB key removed"))
    key = tmdb_key.strip().lower()
    if not TMDB_KEY.match(key):
        return flash_redirect("/settings/lookup", t("That does not look like a TMDB key (32 letters and digits)"), "error")
    accounts.set_setting(imdb.TMDB_KEY_SETTING, key)
    return flash_redirect("/settings/lookup", t("TMDB key saved"))


@router.post("/lookup")
def lookup_save(omdb_key: str = Form(""), remove: str = Form("")):
    """The OMDb key is write-only: it is stored, never shown again and never put into a page, a log or an error."""
    if remove:
        accounts.set_setting(imdb.KEY_SETTING, None)
        return flash_redirect("/settings/lookup", t("OMDb key removed"))
    key = omdb_key.strip()
    if not OMDB_KEY.match(key):
        return flash_redirect("/settings/lookup", t("That does not look like an OMDb key (letters and digits only)"), "error")
    accounts.set_setting(imdb.KEY_SETTING, key)
    return flash_redirect("/settings/lookup", t("OMDb key saved"))


# --------------------------------------------------------------- cookies for downloads

@router.get("/cookies")
def cookies_page(request: Request):
    sites = cookies.sites()
    return render(request, "settings_cookies.html", tab="cookies", sites=sites[:60], more=max(0, len(sites) - 60), has_cookies=bool(sites),
                  max_kb=cookies.MAX_BYTES // 1024, platforms=cookies.platform_status())


@router.post("/cookies")
def cookies_save(text: str = Form(""), remove: str = Form(""), site: str = Form(""), platform: str = Form("")):
    """The cookies are write-only, like the keys: stored, never shown again, never put into a page, a log or an error."""
    if remove:
        if site:
            cookies.remove(site)
            return flash_redirect("/settings/cookies", t("Cookies of {site} removed", site=site))
        cookies.remove()
        return flash_redirect("/settings/cookies", t("Cookies removed"))
    n = cookies.save(text, platform)
    if not n:
        name = cookies.PLATFORM_KEYS.get(platform, ("",))[0]
        if name:
            return flash_redirect("/settings/cookies", t("No {platform} cookies found in that text. Sign in to {platform}, then export the cookies.txt again", platform=name), "error")
        return flash_redirect("/settings/cookies", t("No cookies found in that text. Paste the whole cookies.txt file"), "error")
    return flash_redirect("/settings/cookies", tn("{n} cookie saved", "{n} cookies saved", n))


# --------------------------------------------------------------- impressum

IMPRESSUM_MAX = 20000


@router.get("/impressum")
def impressum_page(request: Request):
    text, live = accounts.impressum()
    return render(request, "settings_impressum.html", tab="impressum", text=text, on=accounts.get_setting("impressum_on") == "1", live=live)


@router.post("/impressum")
def impressum_save(request: Request, text: str = Form(""), enabled: str = Form("")):
    text = text.replace("\r\n", "\n").strip()
    if len(text) > IMPRESSUM_MAX:
        return render(request, "settings_impressum.html", status_code=422, tab="impressum", text=text[:IMPRESSUM_MAX], on=bool(enabled), live=False,
                      error=t("That is too long. The limit is {max} characters", max=IMPRESSUM_MAX))
    accounts.set_setting("impressum", text or None)
    accounts.set_setting("impressum_on", "1" if enabled else None)
    if enabled and not text:
        msg = t("Saved, but the page stays hidden until you write some text")
    elif enabled:
        msg = t("Impressum saved and published. It is linked in the footer of every page")
    else:
        msg = t("Impressum saved. It is switched off, so the page and the footer link are hidden")
    return flash_redirect("/settings/impressum", msg)


# ----------------------------------------------------------- privacy notice

@router.get("/privacy")
def privacy_page(request: Request):
    text, live = accounts.privacy()
    return render(request, "settings_privacy.html", tab="privacy", text=text, on=accounts.get_setting("privacy_on") == "1", live=live)


@router.post("/privacy")
def privacy_save(request: Request, text: str = Form(""), enabled: str = Form("")):
    text = text.replace("\r\n", "\n").strip()
    if len(text) > IMPRESSUM_MAX:
        return render(request, "settings_privacy.html", status_code=422, tab="privacy", text=text[:IMPRESSUM_MAX], on=bool(enabled), live=False,
                      error=t("That is too long. The limit is {max} characters", max=IMPRESSUM_MAX))
    accounts.set_setting("privacy", text or None)
    accounts.set_setting("privacy_on", "1" if enabled else None)
    if enabled and not text:
        msg = t("Saved, but the page stays hidden until you write some text")
    elif enabled:
        msg = t("Privacy notice saved and published. It is linked in the footer of every page")
    else:
        msg = t("Privacy notice saved. It is switched off, so the page and the footer link are hidden")
    return flash_redirect("/settings/privacy", msg)


# --------------------------------------------------------------- security

def qr_matrix(uri: str) -> list[list[int]]:
    return [list(row) for row in segno.make(uri, error="m").matrix]


def render_qr_svg(matrix: list[list[int]], quiet: int = 4, target: int = 260) -> str:
    """Draw the QR as an inline SVG with whole-pixel modules and a symmetric quiet zone (4 modules, per the spec),
    so it renders sharp at its natural size and scans reliably. Dark modules are merged into one path per run."""
    n = len(matrix)
    total = n + 2 * quiet
    px = max(5, target // total)
    parts = []
    for y, row in enumerate(matrix):
        x = 0
        while x < n:
            if row[x]:
                start = x
                while x < n and row[x]:
                    x += 1
                parts.append(f"M{start + quiet} {y + quiet}h{x - start}v1h-{x - start}z")
            else:
                x += 1
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{px * total}" height="{px * total}" viewBox="0 0 {total} {total}" '
            f'shape-rendering="crispEdges" role="img" aria-label="QR code to scan with your authenticator app">'
            f'<rect width="{total}" height="{total}" fill="#fff"/><path d="{"".join(parts)}" fill="#000"/></svg>')


def _qr_svg(uri: str) -> str:
    return render_qr_svg(qr_matrix(uri))


def _security_page(request: Request, status_code: int = 200, **extra):
    me = _fresh(request)
    ctx = dict(tab="security", me=me, sessions=accounts.list_sessions(me["id"]), backup_left=accounts.backup_codes_left(me),
               qr_svg=None, pending_secret=None, new_backup_codes=None)
    if me["totp_pending"] and not me["totp_enabled"]:
        ctx["pending_secret"] = me["totp_pending"]
        ctx["qr_svg"] = _qr_svg(security.totp_uri(me["totp_pending"], me["username"]))
    ctx.update(extra)
    return render(request, "settings_security.html", status_code=status_code, **ctx)


@router.get("/security")
def security_page(request: Request):
    return _security_page(request)


@router.post("/security/password")
def change_password(request: Request, current: str = Form(""), new: str = Form(""), new2: str = Form("")):
    me = _fresh(request)
    if security.login_throttle.blocked(f"pw|{me['id']}"):
        return _security_page(request, 429, error=t("Too many attempts. Wait a few minutes"))
    if not security.verify_password(current, me["password_hash"]):
        security.login_throttle.fail(f"pw|{me['id']}")
        return _security_page(request, 401, error=t("The current password is not correct"))
    problem = security.password_problem(new, me["username"])
    if problem:
        return _security_page(request, 422, error=problem)
    if new != new2:
        return _security_page(request, 422, error=t("The two new passwords do not match"))
    accounts.set_password(me["id"], new)
    accounts.delete_user_sessions(me["id"], keep_hash=me["_session_hash"])   # everyone else is signed out
    return flash_redirect("/settings/security", t("Password changed. Other devices were signed out"))


@router.post("/security/2fa/start")
def twofa_start(request: Request):
    if not _user(request)["totp_enabled"]:
        accounts.start_2fa(_user(request)["id"])
    return RedirectResponse("/settings/security#two-factor", status_code=303)


@router.post("/security/2fa/cancel")
def twofa_cancel(request: Request):
    with db.tx() as c:
        c.execute("UPDATE users SET totp_pending='' WHERE id=?", (_user(request)["id"],))
    return RedirectResponse("/settings/security#two-factor", status_code=303)


@router.post("/security/2fa/enable")
def twofa_enable(request: Request, totp: str = Form(""), code: str = Form("")):
    code = totp or code
    me = _fresh(request)
    if me["totp_enabled"] or not me["totp_pending"]:
        return RedirectResponse("/settings/security#two-factor", status_code=303)
    step = security.totp_verify(me["totp_pending"], code)
    if step is None:
        return _security_page(request, 422, error=t("That code is not valid. Check the clock on your phone and try the next code"))
    codes = accounts.enable_2fa(me["id"], me["totp_pending"], step)
    return _security_page(request, new_backup_codes=codes, ok=t("Two-factor authentication is on"))


@router.post("/security/2fa/disable")
def twofa_disable(request: Request, password: str = Form("")):
    me = _fresh(request)
    if not security.verify_password(password, me["password_hash"]):
        return _security_page(request, 401, error=t("The password is not correct"))
    accounts.disable_2fa(me["id"])
    return flash_redirect("/settings/security#two-factor", t("Two-factor authentication is off"))


@router.post("/security/2fa/backup")
def twofa_backup(request: Request, password: str = Form("")):
    me = _fresh(request)
    if not me["totp_enabled"]:
        return RedirectResponse("/settings/security#two-factor", status_code=303)
    if not security.verify_password(password, me["password_hash"]):
        return _security_page(request, 401, error=t("The password is not correct"))
    return _security_page(request, new_backup_codes=accounts.regenerate_backup_codes(me["id"]), ok=t("New backup codes created; the old ones no longer work"))


@router.post("/security/sessions/revoke-others")
def revoke_others(request: Request):
    me = _user(request)
    accounts.delete_user_sessions(me["id"], keep_hash=me["_session_hash"])
    return flash_redirect("/settings/security", t("Signed out of all other devices"))


# --------------------------------------------------------------- API keys

def _keys_page(request: Request, status_code: int = 200, **extra):
    extra.setdefault("new_key", None)
    return render(request, "settings_keys.html", status_code=status_code, tab="keys",
                  keys=accounts.list_api_keys(_user(request)["id"]), base_url=str(request.base_url).rstrip("/"), **extra)


@router.get("/keys")
def keys_page(request: Request):
    return _keys_page(request)


@router.post("/keys")
def key_create(request: Request, name: str = Form(""), kind: str = Form("browser")):
    key_id, token = accounts.create_api_key(_user(request)["id"], name, kind)
    key = next(k for k in accounts.list_api_keys(_user(request)["id"]) if k["id"] == key_id)
    return _keys_page(request, new_key={"token": token, "name": key["name"], "kind": key["kind"]})


@router.post("/keys/{key_id}/regenerate")
def key_regenerate(request: Request, key_id: int):
    token = accounts.regenerate_api_key(key_id, _user(request)["id"])
    if token is None:
        return flash_redirect("/settings/keys", t("That key no longer exists"), "error")
    key = next(k for k in accounts.list_api_keys(_user(request)["id"]) if k["id"] == key_id)
    return _keys_page(request, new_key={"token": token, "name": key["name"], "kind": key["kind"], "regenerated": True})


@router.post("/keys/{key_id}/delete")
def key_delete(request: Request, key_id: int):
    accounts.delete_api_key(key_id, _user(request)["id"])
    return flash_redirect("/settings/keys", t("API key revoked"))


# -------------------------------------------------------------- AI models

def _ai_page(request: Request, status_code: int = 200, **extra):
    models = accounts.list_models()
    rows = []
    for cap in aisettings.CAPS:
        state = aisettings.describe_state(cap, models)
        options = [m for m in models if m["type"] in aisettings.COMPAT[cap]]
        rows.append({"cap": cap, "label": aisettings.CAP_LABEL[cap], "help": aisettings.CAP_HELP[cap], "state": state, "options": options, "auto": aisettings.auto(cap)})
    with db.tx() as c:
        ai_tag_count = c.execute("SELECT COUNT(*) FROM tags WHERE source='ai'").fetchone()[0]
    return render(request, "settings_ai.html", status_code=status_code, tab="ai", models=models, rows=rows, ai_tag_count=ai_tag_count, worker_limit=accounts.worker_limit(), max_workers=accounts.MAX_WORKERS,
                  types=aisettings.MODEL_TYPES, compat=aisettings.COMPAT, **extra)


@router.get("/ai")
def ai_page(request: Request):
    return _ai_page(request)


@router.post("/ai/assign")
def ai_assign(request: Request, transcribe: str = Form("default"), describe: str = Form("default"), auto_set: str = Form(""),
              auto_transcribe: str = Form(""), auto_describe: str = Form("")):
    chosen = {"transcribe": transcribe, "describe": describe}
    if auto_set:                                          # the form's own check boxes (an unticked box sends nothing)
        accounts.set_setting("ai.auto.transcribe", None if auto_transcribe else "0")
        accounts.set_setting("ai.auto.describe", None if auto_describe else "0")
    models = {str(m["id"]): m for m in accounts.list_models()}
    for cap, value in chosen.items():
        if value == "default":
            accounts.set_setting(f"ai.{cap}", None)
        elif value == "off":
            accounts.set_setting(f"ai.{cap}", "off")
        elif value in models and models[value]["type"] in aisettings.COMPAT[cap]:
            accounts.set_setting(f"ai.{cap}", value)
    return flash_redirect("/settings/ai", t("AI assignments saved. They apply to new items right away"))


@router.post("/ai/concurrency")
def ai_concurrency(request: Request, concurrency: int = Form(1)):
    n = max(1, min(accounts.MAX_WORKERS, concurrency))
    accounts.set_setting("jobs.concurrency", str(n))
    return flash_redirect("/settings/ai", tn("Up to {n} background job at a time", "Up to {n} background jobs at a time", n))


@router.post("/ai/reprocess")
def ai_reprocess(request: Request, step: str = Form("")):
    only = step if step in ("transcribe", "describe") else ""
    count = 0
    with db.tx() as c:
        busy = {r[0] for r in c.execute("SELECT DISTINCT item_id FROM jobs WHERE status IN ('queued','running') AND item_id IS NOT NULL")}
        for (item_id,) in c.execute("SELECT id FROM items ORDER BY id").fetchall():
            if item_id not in busy and pipeline.plan_jobs(c, item_id, only):
                count += 1
    return flash_redirect("/settings/ai", tn("Queued AI processing for {n} item", "Queued AI processing for {n} items", count) if count else t("Nothing to queue: no AI model is assigned, or every item is already queued"))


@router.post("/ai/clear-tags")
def ai_clear_tags(request: Request):
    with db.tx() as c:
        n = db.clear_all_ai_tags(c)
    return flash_redirect("/settings/ai", tn("Removed {n} AI tag. Your own tags were not touched", "Removed {n} AI tags. Your own tags were not touched", n))


def _model_form(request: Request, model: dict | None, status_code: int = 200, **extra):
    presets = aisettings.PRESETS
    return render(request, "settings_ai_model.html", status_code=status_code, tab="ai", model=model, presets=presets,
                  types=aisettings.MODEL_TYPES, **extra)


@router.get("/ai/models/new")
def model_new(request: Request):
    blank = {"id": None, "name": "", "type": "openai", "base_url": "", "model": "", "api_key": "", "command": "", "langs": "eng",
             "language": "", "prompt": "", "timeout": 300, "send_image": 1}
    return _model_form(request, blank)


@router.get("/ai/models/{model_id}")
def model_edit(request: Request, model_id: int):
    model = accounts.get_model(model_id)
    if model is None:
        return flash_redirect("/settings/ai", t("That model no longer exists"), "error")
    return _model_form(request, model | {"has_key": bool(model["api_key"]), "api_key": ""})


def _validate_model(data: dict, model_id: int | None) -> str:
    if not data["name"].strip():
        return t("Give the model a name")
    other = next((m for m in accounts.list_models() if m["name"].lower() == data["name"].strip().lower() and m["id"] != model_id), None)
    if other:
        return t("Another model already has that name")
    if data["type"] not in aisettings.MODEL_TYPES:
        return t("Choose a model type")
    if data["type"] == "openai":
        if not data["base_url"].startswith(("http://", "https://")):
            return t("The base URL must start with http:// or https://")
        if not data["model"].strip():
            return t("Enter the model name the server should use")
    if data["type"] == "command" and not get_settings().allow_command_models:
        return t(aisettings.COMMANDS_OFF)
    if data["type"] == "command" and "{input}" not in data["command"]:
        return t("The command must contain {input}, which is replaced by the file path")
    return ""


def _form_data(name, type, base_url, model, api_key, command, langs, language, prompt, timeout, send_image) -> dict:
    return {"name": name.strip(), "type": type, "base_url": base_url.strip(), "model": model.strip(), "api_key": api_key.strip(),
            "command": command.strip(), "langs": langs.strip() or "eng", "language": language.strip(), "prompt": prompt.strip(),
            "timeout": timeout or 300, "send_image": 1 if send_image else 0}


@router.post("/ai/models")
def model_create(request: Request, name: str = Form(""), type: str = Form("openai"), base_url: str = Form(""), model: str = Form(""),
                 api_key: str = Form(""), command: str = Form(""), langs: str = Form("eng"), language: str = Form(""),
                 prompt: str = Form(""), timeout: int = Form(300), send_image: str = Form("")):
    data = _form_data(name, type, base_url, model, api_key, command, langs, language, prompt, timeout, send_image)
    err = _validate_model(data, None)
    if err:
        return _model_form(request, data | {"id": None}, 422, error=err)
    accounts.save_model(None, data)
    return flash_redirect("/settings/ai", t("Model “{name}” added. Assign it below to start using it", name=data["name"]))


@router.post("/ai/models/{model_id}")
def model_update(request: Request, model_id: int, name: str = Form(""), type: str = Form("openai"), base_url: str = Form(""),
                 model: str = Form(""), api_key: str = Form(""), command: str = Form(""), langs: str = Form("eng"), language: str = Form(""),
                 prompt: str = Form(""), timeout: int = Form(300), send_image: str = Form(""), clear_key: str = Form("")):
    existing = accounts.get_model(model_id)
    if existing is None:
        return flash_redirect("/settings/ai", t("That model no longer exists"), "error")
    data = _form_data(name, type, base_url, model, api_key, command, langs, language, prompt, timeout, send_image)
    err = _validate_model(data, model_id)
    if err:
        return _model_form(request, data | {"id": model_id, "has_key": bool(existing["api_key"])}, 422, error=err)
    accounts.save_model(model_id, data, clear_key=bool(clear_key))
    return flash_redirect("/settings/ai", t("Model “{name}” saved", name=data["name"]))


@router.post("/ai/models/{model_id}/delete")
def model_delete(request: Request, model_id: int):
    accounts.delete_model(model_id)
    return flash_redirect("/settings/ai", t("Model deleted"))


@router.post("/ai/test")
def model_test(request: Request, id: str = Form(""), type: str = Form(""), base_url: str = Form(""), model: str = Form(""),
               api_key: str = Form(""), command: str = Form("")):
    key = api_key.strip()
    if not key and id.isdigit():                    # editing: the form never contains the stored key, so use it for the test
        stored = accounts.get_model(int(id))
        key = stored["api_key"] if stored else ""
    ok, message, ids = aisettings.test_model({"type": type, "base_url": base_url, "model": model, "api_key": key, "command": command})
    return render(request, "ai_test_result.html", ok=ok, message=message, model_ids=ids, value=model.strip())
