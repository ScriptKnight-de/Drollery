// A reload must not lose the place in a film or an album. As soon as the page is about to be left, the player is paused
// (otherwise the old page goes on playing sound while the new one loads) and where it was is noted for this tab. The page
// that comes back jumps there, and plays on if it was playing. Browsers may refuse to start sound by themselves after a
// reload; the player then waits at the right spot.
(function () {
  var video = document.querySelector(".frame video"), audio = document.getElementById("player");
  var media = video || (audio && document.getElementById("tracklist") ? audio : null);
  if (!media || !window.sessionStorage) return;
  var KEY = "drollery.resume:" + location.pathname, leavingElsewhere = 0, resumeAfterStay = false;

  function rows() { return Array.prototype.slice.call(document.querySelectorAll("#tracklist [data-track]")); }
  function save() {
    var track = document.querySelector("#tracklist [data-track].playing");
    if (!media.currentSrc || media.ended || (!media.currentTime && media.paused)) {
      try { sessionStorage.removeItem(KEY); } catch (e) {}
      return;
    }
    var state = { t: media.currentTime, playing: !media.paused, volume: media.volume, muted: media.muted, rate: media.playbackRate,
                  track: track ? track.id : "" };
    try { sessionStorage.setItem(KEY, JSON.stringify(state)); } catch (e) {}
  }

  // a download or a link that opens another app (mail, SMS, a messenger) also fires "beforeunload", but the page stays
  document.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest("a[href]");
    if (a && (a.hasAttribute("download") || a.target === "_blank" || !/^https?:$/.test(a.protocol))) leavingElsewhere = Date.now();
  }, true);

  window.addEventListener("beforeunload", function () {
    if (Date.now() - leavingElsewhere < 1000) return;
    save();
    resumeAfterStay = !media.paused;
    media.pause();
  });
  window.addEventListener("pageshow", function (e) {                 // back button: the page was kept, carry on
    if (e.persisted && resumeAfterStay) media.play().catch(function () {});
  });

  var saved = null;
  try { saved = JSON.parse(sessionStorage.getItem(KEY) || "null"); sessionStorage.removeItem(KEY); } catch (e) {}
  if (!saved) return;
  var nav = window.performance && performance.getEntriesByType && performance.getEntriesByType("navigation")[0];
  var reloaded = !!nav && nav.type === "reload";

  function apply() {
    media.volume = saved.volume; media.muted = saved.muted; media.playbackRate = saved.rate;
    if (!media.duration || saved.t < media.duration - 1) media.currentTime = saved.t;
    if (saved.playing && reloaded) media.play().catch(function () {});
  }
  if (video) {
    if (video.readyState >= 1) apply(); else video.addEventListener("loadedmetadata", apply, { once: true });
    return;
  }
  var row = rows().filter(function (r) { return r.id === saved.track; })[0];
  if (!row) return;
  audio.preload = "metadata";
  audio.addEventListener("loadedmetadata", apply, { once: true });
  rows().forEach(function (r) { r.classList.toggle("playing", r === row); });
  // player.js keeps track of the current row, so the track is picked the way a person would pick it
  row.querySelector(".play").click();
  if (!(saved.playing && reloaded)) audio.pause();
})();
