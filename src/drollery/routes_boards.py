"""Pages of the soundboards. Everybody signed in can play them; changing them needs the editor role (see access.py)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from . import boards, db
from .deps import api_auth, web_auth
from .i18n import t
from .web import flash_redirect, public_item, render

router = APIRouter(dependencies=[Depends(web_auth)])
api = APIRouter(prefix="/api/v1", dependencies=[Depends(api_auth)])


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


# -------------------------------------------------------------------- API

def _full(c, board_id: int) -> dict:
    board = _board(c, board_id)
    return {"id": board["id"], "name": board["name"], "sounds": [public_item(db.get_item(c, i)) for i in boards.ids_of(c, board_id)]}


async def _body(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(422, "the body must be JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(422, "the body must be a JSON object")
    return body


@api.get("/boards")
def api_boards():
    with db.tx() as c:
        return {"boards": boards.all_boards(c)}


@api.post("/boards", status_code=201)
async def api_create_board(request: Request):
    name = str((await _body(request)).get("name", ""))
    if not boards.clean_name(name):
        raise HTTPException(422, "name must not be empty")
    with db.tx() as c:
        return _full(c, boards.create(c, name))


@api.get("/boards/{board_id}")
def api_board(board_id: int):
    with db.tx() as c:
        return _full(c, board_id)


@api.patch("/boards/{board_id}")
async def api_change_board(board_id: int, request: Request):
    """`name` renames. `sounds` (a list of item ids) says exactly which sounds are on the board, in order. With `expected`
    (the ids the change was made from) nothing happens and the answer is 409 when the board holds something else by now."""
    body = await _body(request)
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")                   # nobody else writes between the comparison and the change
        _board(c, board_id)
        if isinstance(body.get("expected"), list) and body["expected"] != boards.ids_of(c, board_id):
            raise HTTPException(409, "the soundboard has changed meanwhile")
        if boards.clean_name(str(body.get("name") or "")):
            boards.rename(c, board_id, str(body["name"]))
        if isinstance(body.get("sounds"), list):
            boards.set_sounds(c, board_id, [i for i in body["sounds"] if isinstance(i, int) and not isinstance(i, bool)])
        return _full(c, board_id)


@api.delete("/boards/{board_id}", status_code=204)
def api_delete_board(board_id: int):
    with db.tx() as c:
        _board(c, board_id)
        boards.delete(c, board_id)
