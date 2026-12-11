// Arranging a soundboard by dragging. Pointer events, so it works with a finger as well as a mouse (the browser's own
// drag and drop does not work on touch screens). The arrow buttons do the same without this script.
(function () {
  var board = document.getElementById("board");
  if (!board || !window.fetch) return;
  var moving = null;

  function order() { return Array.prototype.map.call(board.querySelectorAll(".pad"), function (p) { return p.dataset.id; }).join(","); }

  board.addEventListener("pointerdown", function (e) {
    var handle = e.target.closest("[data-drag]");
    if (!handle || e.button > 0) return;
    e.preventDefault();
    moving = { pad: handle.closest(".pad"), before: order(), handle: handle };
    moving.pad.classList.add("moving");
    handle.setPointerCapture(e.pointerId);
  });
  board.addEventListener("pointermove", function (e) {
    if (!moving) return;
    var under = document.elementFromPoint(e.clientX, e.clientY);
    var other = under && under.closest(".pad");
    if (other && other !== moving.pad && other.parentNode === board) {
      var pads = Array.prototype.slice.call(board.children);
      var later = pads.indexOf(other) > pads.indexOf(moving.pad);
      board.insertBefore(moving.pad, later ? other.nextSibling : other);
      moving.handle.setPointerCapture(e.pointerId);          // moving the pad in the page lets go of it
    }
    // near the top or bottom of the window the page scrolls along
    if (e.clientY < 80) window.scrollBy(0, -12); else if (e.clientY > window.innerHeight - 80) window.scrollBy(0, 12);
  });
  function drop() {
    if (!moving) return;
    var done = moving;
    moving = null;
    done.pad.classList.remove("moving");
    var now = order();
    if (now === done.before) return;
    var data = new FormData();
    data.append("ids", now);
    fetch(board.dataset.order, { method: "POST", body: data, credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error("status " + r.status); })
      .catch(function () { location.reload(); });            // show what the server really holds
  }
  board.addEventListener("pointerup", drop);
  board.addEventListener("pointercancel", drop);
})();
