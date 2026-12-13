"""Who may do what. There is one library that everybody who can sign in sees; the role says what they may change.

  admin    everything, including users and the settings of the server
  editor   add, edit, delete and share items
  viewer   look, play and download

Everyone looks after their own account (profile, password, two-factor, API keys). An API key has the rights of the person
it belongs to. The rules are checked in one place (deps.py) for every signed-in request; a settings page or a write that
is not listed here as allowed is refused.
"""
from __future__ import annotations

import re

from .i18n import N_

ROLES = ("admin", "editor", "viewer")
ROLE_LABELS = {"admin": N_("Admin"), "editor": N_("Editor"), "viewer": N_("Viewer")}

OWN_SETTINGS = ("profile", "security", "keys", "about")            # everyone
EDITOR_SETTINGS = ("shares", "tags", "duplicates")                 # everyone who may edit
ADMIN_ONLY = ("/settings/shares/public-url", "/settings/shares/limits")   # server-wide choices on a page editors may see
# pages that only make sense for someone who changes things (some of them ask other websites)
EDIT_PAGES = re.compile(r"^(/albums/new|/movies/new|/people/new|/people/\d+/merge|/items/\d+/(card|frame)"
                        r"|/(albums|movies)/\d+/lookup(/.*)?|/api/v1/items/\d+/(shares|lookup))/?$")


def can_edit(role: str) -> bool:
    return role in ("admin", "editor")


def allowed(role: str, method: str, path: str) -> bool:
    if role == "admin":
        return True
    writes = method not in ("GET", "HEAD", "OPTIONS")
    if path == "/settings" or path.startswith("/settings/"):
        section = path.split("/")[2] if path.count("/") >= 2 else ""
        if section in OWN_SETTINGS or not section:
            return True
        return role == "editor" and section in EDITOR_SETTINGS and path.rstrip("/") not in ADMIN_ONLY
    if role == "editor":
        return True
    return not writes and not EDIT_PAGES.match(path)
