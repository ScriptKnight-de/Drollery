"""Cookies for downloads: a site that wants you signed in (YouTube's age check, a members-only gallery) is fetched with the
cookies of a browser that is signed in. The person pastes a cookies.txt (the Netscape format every browser exporter writes)
into Settings; it is stored on this server, never shown again, and only sent to the sites it names. yt-dlp and gallery-dl read
it as a file (a copy for each job, because yt-dlp writes back to the file it is given); direct downloads get it as a cookie jar."""
from __future__ import annotations

import re
from pathlib import Path
from typing import NamedTuple

from . import accounts

SETTING = "download_cookies"
MAX_BYTES = 512 * 1024
HEADER = "# Netscape HTTP Cookie File"
_HTTPONLY = "#HttpOnly_"


class Cookie(NamedTuple):
    domain: str
    subdomains: str
    path: str
    secure: str
    expires: str
    name: str
    value: str


def parse(text: str) -> list[Cookie]:
    """The valid cookie lines of a cookies.txt. Comments, blank lines and anything that is not a cookie are skipped."""
    out: list[Cookie] = []
    for raw in text.splitlines():
        line = raw.strip("\r\n")
        if line.startswith(_HTTPONLY):                       # a cookie the page's scripts cannot read: still a cookie
            line = line[len(_HTTPONLY):]
        elif not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 7:
            parts = re.split(r"\s+", line.strip(), maxsplit=6)       # pasted with spaces instead of tabs
        if len(parts) != 7:
            continue
        domain, subdomains, path, secure, expires, name, value = (p.strip() for p in parts)
        if not re.fullmatch(r"\.?[A-Za-z0-9][A-Za-z0-9.\-]*", domain) or "." not in domain.lstrip("."):
            continue
        if subdomains.upper() not in ("TRUE", "FALSE") or secure.upper() not in ("TRUE", "FALSE") or not path.startswith("/") or not expires.isdigit() or not name:
            continue
        out.append(Cookie(domain, subdomains.upper(), path, secure.upper(), expires, name, value))
    return out


def normalize(text: str) -> str:
    """The cookies.txt to store: the header yt-dlp insists on, then only the valid lines."""
    return HEADER + "\n" + "\n".join("\t".join(c) for c in parse(text)) + "\n"


def stored() -> str:
    return accounts.get_setting(SETTING) or ""


# The usual platforms: key, name and the domains their cookies belong to. Any other site works too: choose "Any other site"
# on the Cookies page and paste its cookies.txt.
PLATFORMS: list[tuple[str, str, tuple[str, ...]]] = [
    ("youtube", "YouTube", ("youtube.com", "google.com", "googlevideo.com", "youtu.be")),
    ("instagram", "Instagram", ("instagram.com",)),
    ("tiktok", "TikTok", ("tiktok.com",)),
    ("x", "X (Twitter)", ("x.com", "twitter.com")),
    ("facebook", "Facebook", ("facebook.com", "fb.com")),
    ("reddit", "Reddit", ("reddit.com", "redd.it")),
    ("vimeo", "Vimeo", ("vimeo.com",)),
    ("twitch", "Twitch", ("twitch.tv",)),
    ("pinterest", "Pinterest", ("pinterest.com", "pinterest.de")),
    ("tumblr", "Tumblr", ("tumblr.com",)),
    ("soundcloud", "SoundCloud", ("soundcloud.com",)),
    ("bilibili", "Bilibili", ("bilibili.com",)),
    ("dailymotion", "Dailymotion", ("dailymotion.com",)),
    ("patreon", "Patreon", ("patreon.com",)),
]
PLATFORM_KEYS = {k: (name, doms) for k, name, doms in PLATFORMS}


def _matches(domain: str, domains: tuple[str, ...]) -> bool:
    d = domain.lstrip(".").lower()
    return any(d == x or d.endswith("." + x) for x in domains)


def _store(items: list[Cookie]) -> None:
    accounts.set_setting(SETTING, HEADER + "\n" + "\n".join("\t".join(c) for c in items) + "\n" if items else None)


def save(text: str, platform: str = "") -> int:
    """Store pasted cookies. Returns how many were stored; 0 means nothing was stored.

    The new cookies replace the saved cookies of the same domains and leave every other site alone. With a platform chosen,
    only the cookies of that platform are taken from the text, so a whole-browser export is fine."""
    if len(text.encode("utf-8", "replace")) > MAX_BYTES:
        return 0
    new = parse(text)
    if platform in PLATFORM_KEYS:
        new = [c for c in new if _matches(c.domain, PLATFORM_KEYS[platform][1])]
    if not new:
        return 0
    replaced = {c.domain.lstrip(".").lower() for c in new}
    kept = [c for c in parse(stored()) if c.domain.lstrip(".").lower() not in replaced]
    _store(kept + new)
    return len(new)


def remove(site: str = "") -> None:
    """Forget every cookie (no site given) or only the cookies of one site as listed by sites()."""
    if not site:
        accounts.set_setting(SETTING, None)
        return
    _store([c for c in parse(stored()) if c.domain.lstrip(".").removeprefix("www.").lower() != site.lower()])


def platform_status() -> list[dict]:
    """For each known platform: is a cookie saved for it."""
    have = [c.domain for c in parse(stored())]
    return [{"key": k, "name": name, "saved": any(_matches(d, doms) for d in have)} for k, name, doms in PLATFORMS]


def sites() -> list[str]:
    """The sites the stored cookies belong to (the names are shown, the values never)."""
    return sorted({c.domain.lstrip(".").removeprefix("www.") for c in parse(stored())})


def write_file(folder: Path) -> Path | None:
    """A private copy of the cookies for one job (yt-dlp rewrites the file it is given), or None when there are none."""
    text = stored()
    if not text:
        return None
    path = folder / "cookies.txt"
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


def apply_to_client(client) -> None:
    """Put the stored cookies on an httpx client; a cookie is only sent to the domain it was made for."""
    for c in parse(stored()):
        client.cookies.set(c.name, c.value, domain=c.domain if c.domain.startswith(".") or c.subdomains == "FALSE" else "." + c.domain, path=c.path)
