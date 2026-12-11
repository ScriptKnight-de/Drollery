// The share panel: the "custom" duration fields, and the share buttons on track rows that pick that track in the panel.
// Everything looks the elements up when it is needed, so the panel can be replaced (see keepplaying.js).
(function () {
  function sync() {
    var sel = document.getElementById("sh-preset"), box = document.getElementById("sh-custom");
    if (sel && box) box.hidden = sel.value !== "custom";
  }
  document.addEventListener("change", function (e) { if (e.target && e.target.id === "sh-preset") sync(); });
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-share-track]");
    if (!b) return;
    var what = document.getElementById("sh-track"), panel = document.getElementById("share");
    if (what) what.value = b.dataset.shareTrack;
    if (panel) { panel.scrollIntoView({ behavior: "smooth", block: "start" }); if (what) what.focus({ preventScroll: true }); }
  });
  // The phone's own share sheet lists every messenger that is installed (Signal, iMessage, Matrix ...). It needs https, so
  // the button stays hidden where the browser has no navigator.share.
  function showNative() {
    if (!navigator.share) return;
    document.querySelectorAll("[data-native-share]").forEach(function (b) { b.hidden = false; });
  }
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-native-share]");
    if (!b || !navigator.share) return;
    navigator.share({ title: b.dataset.title, text: b.dataset.title, url: b.dataset.url }).catch(function () {});     // closing the sheet is not an error
  });
  // "Send the file itself": the picture, clip, sound or track goes to the chat as a file, so a messenger plays a GIF right there. The file is
  // fetched ahead (a share sheet must open within a moment of the tap, or the browser refuses it), and the button only appears
  // where the browser can share files at all (phones over https).
  var EXT = { "image/gif": ".gif", "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "video/mp4": ".mp4", "video/webm": ".webm",
              "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/ogg": ".ogg", "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/flac": ".flac", "audio/aac": ".aac" };
  var fileCache = {};
  function fileFor(b) {
    var src = b.dataset.src;
    if (!fileCache[src]) {
      fileCache[src] = fetch(src, { credentials: "same-origin" }).then(function (r) {
        if (!r.ok) throw new Error("fetch");
        return r.blob();
      }).then(function (blob) {
        if (blob.size > Number(b.dataset.max)) throw new Error("big");
        var type = blob.type || "application/octet-stream", name = b.dataset.name;
        if (EXT[type]) name = name.replace(/\.[A-Za-z0-9]+$/, "") + EXT[type];       // a browser-friendly copy is an MP4 whatever the original was
        return new File([blob], name, { type: type });
      });
      fileCache[src].catch(function () { delete fileCache[src]; });
    }
    return fileCache[src];
  }
  function showFile() {
    if (!navigator.share || !navigator.canShare || !window.File) return;
    document.querySelectorAll("[data-share-file]").forEach(function (b) {
      if (!b.hidden) return;
      var probe;
      try { probe = navigator.canShare({ files: [new File([""], "x.gif", { type: "image/gif" })] }); } catch (e) { probe = false; }
      if (!probe) return;
      b.hidden = false;
      b.parentNode.querySelectorAll("[data-share-file-note]").forEach(function (n) { n.hidden = false; });
      fileFor(b).catch(function () {});
    });
  }
  // an album: the list says which track the button sends; it is fetched ahead like a single file
  document.addEventListener("change", function (e) {
    var pick = e.target;
    if (!pick || !pick.matches || !pick.matches("[data-share-pick]")) return;
    var b = pick.parentNode.querySelector("[data-share-file]"), o = pick.options[pick.selectedIndex];
    b.dataset.src = pick.value; b.dataset.name = o.dataset.name; b.dataset.title = o.dataset.title;
    fileFor(b).catch(function () {});
  });
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-share-file]");
    if (!b) return;
    fileFor(b).then(function (file) {
      if (!navigator.canShare({ files: [file] })) throw new Error("type");
      return navigator.share({ files: [file], title: b.dataset.title });
    }).catch(function (err) {
      if (err && err.name === "AbortError") return;                                  // closing the sheet is not an error
      alert(b.dataset.failed);
    });
  });
  window.initSharePanel = function () { sync(); showNative(); showFile(); };
  sync(); showNative(); showFile();
})();
