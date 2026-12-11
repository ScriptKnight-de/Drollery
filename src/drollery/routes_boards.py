"""Pages of the soundboards. Everybody signed in can play them; changing them needs the editor role (see access.py)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from . import boards, db
from .deps import web_auth
from .i18n import t
from .web import flash_redirect, render

router = APIRouter(dependencies=[Depends(web_auth)])


def _board(c, board_id: int) -> dict:
    board = boards.get(c, board_id)
    if board is None:
        raise HTTPException(404, "board not found")
    return board


def _to(board_id: int) -> RedirectResponse:
    return RedirectResponse(f"/boards/{board_id}?edit=1", status_code=303)


@router.get("/boards")
def board_list(request: Request):
    with db.tx() as c:
        return render(request, "boards.html", boards=boards.all_boards(c))


@router.post("/boards")
def board_create(name: str = Form("")):
    if not boards.clean_name(name):
        return flash_redirect("/boards", t("Give the soundboard a name"), "error")
    with db.tx() as c:
        board_id = boards.create(c, name)
    return _to(board_id)


@router.get("/boards/{board_id}")
def board_page(request: Request, board_id: int, edit: int = 0, q: str = ""):
    with db.tx() as c:
        board = _board(c, board_id)
        editing = bool(edit)
        return render(request, "board.html", board=board, sounds=boards.sounds(c, board_id), editing=editing, q=q,
                      candidates=boards.candidates(c, board_id, q) if editing else [])


@router.post("/boards/{board_id}/rename")
def board_rename(board_id: int, name: str = Form("")):
    with db.tx() as c:
        _board(c, board_id)
        if boards.clean_name(name):
            boards.rename(c, board_id, name)
    return _to(board_id)


@router.post("/boards/{board_id}/delete")
def board_delete(board_id: int):
    with db.tx() as c:
        _board(c, board_id)
        boards.delete(c, board_id)
    return flash_redirect("/boards", t("Soundboard deleted. The sounds are still in your library"))


@router.post("/boards/{board_id}/add")
def board_add(board_id: int, item_id: int = Form(...), q: str = Form("")):
    with db.tx() as c:
        _board(c, board_id)
        boards.add(c, board_id, item_id)
    from urllib.parse import quote
    return RedirectResponse(f"/boards/{board_id}?edit=1&q={quote(q)}#add", status_code=303)


@router.post("/boards/{board_id}/remove")
def board_remove(board_id: int, item_id: int = Form(...)):
    with db.tx() as c:
        _board(c, board_id)
        boards.remove(c, board_id, item_id)
    return _to(board_id)


@router.post("/boards/{board_id}/move")
def board_move(board_id: int, item_id: int = Form(...), step: int = Form(...)):
    with db.tx() as c:
        _board(c, board_id)
        boards.move(c, board_id, item_id, step)
    return _to(board_id)


@router.post("/boards/{board_id}/order")
def board_order(board_id: int, ids: str = Form("")):
    """The new order after dragging (sent by boards.js)."""
    with db.tx() as c:
        _board(c, board_id)
        boards.reorder(c, board_id, [int(x) for x in ids.split(",") if x.isdigit()][: boards.MOST_SOUNDS])
    return Response(status_code=204)


@router.post("/items/{item_id}/boards")
def item_to_board(item_id: int, board_id: str = Form(""), name: str = Form("")):
    """From a sound's own page: put it on a board that exists, or on a new one."""
    back = f"/items/{item_id}"
    with db.tx() as c:
        item = db.get_item(c, item_id)
        if item is None or item["kind"] != "audio":
            raise HTTPException(404, "sound not found")
        if boards.clean_name(name):
            target = boards.create(c, name)
        elif board_id.isdigit() and boards.get(c, int(board_id)):
            target = int(board_id)
        else:
            return flash_redirect(back, t("Choose a soundboard or name a new one"), "error")
        added = boards.add(c, target, item_id)
        label = boards.get(c, target)["name"]
    return flash_redirect(back, t("Added to {name}", name=label) if added else t("It is on {name} already", name=label))
