"""Soundboards: collections of sounds in an order the person chooses. A sound can be on any number of boards."""
from __future__ import annotations

import time

from . import db

NAME_LENGTH = 60
MOST_SOUNDS = 300          # on one board


def clean_name(name: str) -> str:
    return " ".join(name.split())[:NAME_LENGTH]


def all_boards(c) -> list[dict]:
    return [dict(r) for r in c.execute(
        "SELECT b.id, b.name, COUNT(bi.item_id) AS sounds FROM boards b LEFT JOIN board_items bi ON bi.board_id=b.id "
        "GROUP BY b.id ORDER BY b.name COLLATE NOCASE, b.id")]


def get(c, board_id: int) -> dict | None:
    row = c.execute("SELECT * FROM boards WHERE id=?", (board_id,)).fetchone()
    return dict(row) if row else None


def create(c, name: str) -> int:
    return c.execute("INSERT INTO boards(name, created_at) VALUES (?,?)", (clean_name(name), time.time())).lastrowid


def rename(c, board_id: int, name: str) -> None:
    c.execute("UPDATE boards SET name=? WHERE id=?", (clean_name(name), board_id))


def delete(c, board_id: int) -> None:
    """The board only: the sounds on it stay in the library."""
    c.execute("DELETE FROM boards WHERE id=?", (board_id,))


def sounds(c, board_id: int) -> list[dict]:
    """The sounds of a board in their order."""
    return [dict(r) for r in c.execute(
        "SELECT i.* FROM board_items bi JOIN items i ON i.id=bi.item_id WHERE bi.board_id=? ORDER BY bi.position, bi.item_id", (board_id,))]


def ids_of(c, board_id: int) -> list[int]:
    return [r[0] for r in c.execute("SELECT item_id FROM board_items WHERE board_id=? ORDER BY position, item_id", (board_id,))]


def boards_with(c, item_id: int) -> set[int]:
    return {r[0] for r in c.execute("SELECT board_id FROM board_items WHERE item_id=?", (item_id,))}


def add(c, board_id: int, item_id: int) -> bool:
    """Put a sound at the end of a board. False when it is not a sound, is there already, or the board is full."""
    if not c.execute("SELECT 1 FROM items WHERE id=? AND kind='audio'", (item_id,)).fetchone():
        return False
    have = ids_of(c, board_id)
    if item_id in have or len(have) >= MOST_SOUNDS:
        return False
    last = c.execute("SELECT COALESCE(MAX(position), 0) FROM board_items WHERE board_id=?", (board_id,)).fetchone()[0]
    c.execute("INSERT INTO board_items(board_id, item_id, position) VALUES (?,?,?)", (board_id, item_id, last + 1))
    return True


def remove(c, board_id: int, item_id: int) -> None:
    c.execute("DELETE FROM board_items WHERE board_id=? AND item_id=?", (board_id, item_id))


def reorder(c, board_id: int, wanted: list[int]) -> None:
    """Put the board in the order of `wanted`. Ids that are not on the board are ignored, and sounds that `wanted` leaves
    out (added by someone else meanwhile) keep their place after the rest."""
    have = ids_of(c, board_id)
    ordered = [i for i in dict.fromkeys(wanted) if i in have]
    ordered += [i for i in have if i not in ordered]
    for position, item_id in enumerate(ordered, 1):
        c.execute("UPDATE board_items SET position=? WHERE board_id=? AND item_id=?", (position, board_id, item_id))


def move(c, board_id: int, item_id: int, step: int) -> None:
    """One place earlier (step -1) or later (step 1)."""
    have = ids_of(c, board_id)
    if item_id not in have:
        return
    at = have.index(item_id)
    to = max(0, min(len(have) - 1, at + (1 if step > 0 else -1)))
    have.insert(to, have.pop(at))
    reorder(c, board_id, have)


def set_sounds(c, board_id: int, wanted: list[int]) -> None:
    """Make the board hold exactly these sounds in this order. Ids that are no sounds are ignored."""
    wanted = list(dict.fromkeys(wanted))[:MOST_SOUNDS]
    for item_id in ids_of(c, board_id):
        if item_id not in wanted:
            remove(c, board_id, item_id)
    for item_id in wanted:
        add(c, board_id, item_id)
    reorder(c, board_id, wanted)


def candidates(c, board_id: int, query: str, limit: int = 40) -> list[dict]:
    """Sounds that are not on the board yet, matching the search."""
    on_board = set(ids_of(c, board_id))
    found = db.search(c, query, "audio", "", limit + len(on_board), 0)
    return [i for i in found if i["id"] not in on_board][:limit]
