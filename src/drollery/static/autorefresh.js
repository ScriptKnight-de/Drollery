// New cards without a reload. A link is downloaded by a background job; when it ends (or anything else changes the library)
// the grid is fetched again with the filters that are set. The page asks a tiny endpoint for a fingerprint of the library:
// quickly (every 3 s) while jobs run, slowly (every 15 s) otherwise, and not at all while the tab is hidden.
// The grid is left alone while a selection is being made, while the page is scrolled down (it would jump back to the first
// page) and while a field of the toolbar has the keyboard; it is refreshed as soon as that is over.
(function () {
  var grid = document.getElementById("grid");
  if (!grid || !grid.dataset.pulse || !window.fetch) return;
  var sig = grid.dataset.sig || "", timer = null, stale = false, busy = false;

  function selecting() { var bar = document.getElementById("bulkbar"); return !!bar && !bar.hidden; }
  function typing() { var a = document.activeElement; return !!a && a.closest && !!a.closest(".toolbar") && /^(input|select|textarea)$/i.test(a.tagName); }
  function calm() { return !selecting() && !typing() && window.scrollY < 300; }
  function refresh() {
    stale = false;
    document.body.dispatchEvent(new CustomEvent("drollery:refresh"));
  }
  function next(fast) { clearTimeout(timer); timer = setTimeout(poll, fast ? 3000 : 15000); }
  function poll() {
    if (document.hidden) { next(false); return; }
    fetch(grid.dataset.pulse, { credentials: "same-origin", cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) { next(false); return; }
        if (d.sig !== sig) { sig = d.sig; stale = true; }
        if (stale && calm()) refresh();
        next(d.busy || stale);
      })
      .catch(function () { next(false); });
  }
  document.addEventListener("visibilitychange", function () { if (!document.hidden) { clearTimeout(timer); poll(); } });
  window.addEventListener("scroll", function () { if (stale && calm()) refresh(); }, { passive: true });
  document.addEventListener("pagehide", function () { clearTimeout(timer); });
  next(grid.dataset.sig && !/:0$/.test(grid.dataset.sig));
})();
