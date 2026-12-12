"""One action for several items at once: the selection on the library page and the same thing in the API."""
from __future__ import annotations

from dataclasses import dataclass

from . import db, people, pipeline, trash
from .i18n import N_

MAX = 500                  # items one bulk action may touch
ACTIONS = ("tag_add", "tag_remove", "person_add", "person_remove", "ai", "delete")


class BulkError(ValueError):
    """The message is an English catalog key; the caller translates it."""


@dataclass
class Result:
    done: int = 0           # items that were changed
    gone: int = 0           # ids that are not in the library
    undo: str = ""          # token to bring deleted items back (see trash.restore)
    names: str = ""         # the people of a person action, for the message


def ids_of(raw) -> list[int]:
    """Item ids from a comma separated text or a list; each once, in order."""
    parts = raw.replace(" ", "").split(",") if isinstance(raw, str) else raw
    return list(dict.fromkeys(int(x) for x in parts if str(x).isdigit() and int(x) > 0))


def run(action: str, wanted: list[int], tags: list[str] = (), person_ids: list[int] = (), step: str = "") -> Result:
    if action not in ACTIONS or not wanted:
        raise BulkError(N_("Select some items and choose an action"))
    if len(wanted) > MAX:
        raise BulkError("TOO_MANY")
    new_tags = list(dict.fromkeys(db.normalize_tag(x) for x in tags if db.normalize_tag(x)))
    if action in ("tag_add", "tag_remove") and not new_tags:
        raise BulkError(N_("Type at least one tag"))
    persons: list[dict] = []
    if action in ("person_add", "person_remove"):
        with db.tx() as c:
            persons = [p for p in (people.get(c, x) for x in list(person_ids)[:50]) if p is not None]
        if not persons:
            raise BulkError(N_("Choose a person"))
    result = Result(names=", ".join(p["name"] for p in persons))
    with db.tx() as c:
        have = {r["id"] for r in c.execute(f"SELECT id FROM items WHERE id IN ({','.join('?' * len(wanted))})", wanted)}
        found = [i for i in wanted if i in have]
        if action == "delete":
            doomed = [db.get_item(c, i) for i in found]
        elif action == "ai":
            busy = {r[0] for r in c.execute("SELECT DISTINCT item_id FROM jobs WHERE status IN ('queued','running') AND item_id IS NOT NULL")}
        for i in found:
            if action == "tag_add":
                mine = db.get_item(c, i)["tags"]
                db.set_user_tags(c, i, mine + [x for x in new_tags if x not in mine])
                result.done += 1
            elif action == "tag_remove":
                mine = db.get_item(c, i)["tags"]
                if any(x in mine for x in new_tags):
                    db.set_user_tags(c, i, [x for x in mine if x not in new_tags])
                    result.done += 1
            elif action == "person_add":
                changed = [people.link(c, i, p["id"]) for p in persons]
                result.done += 1 if any(changed) else 0              # an item counts once, however many people were new on it
            elif action == "person_remove":
                had = [p for p in persons if c.execute("SELECT 1 FROM item_people WHERE item_id=? AND person_id=?", (i, p["id"])).fetchone()]
                for p in had:
                    people.unlink(c, i, p["id"])
                result.done += 1 if had else 0
            elif action == "ai":
                if i not in busy and pipeline.plan_jobs(c, i, step if step in ("transcribe", "describe") else ""):
                    result.done += 1
    if action == "delete":                                            # the files go outside the transaction, like a single delete
        result.undo = trash.delete(doomed) if doomed else ""
        result.done += len(doomed)
    result.gone = len(wanted) - len(found)
    return result
