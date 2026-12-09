/* ReelSmith landing: hero video source picking, layered parallax, lazy clip loops, nav state. */
(function () {
  "use strict";
  var reduce = window.matchMedia("(prefers-reduced-motion: reduce)");
  var conn = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
  var yr = document.getElementById("yr");
  if (yr) yr.textContent = String(new Date().getFullYear());

  /* ---------- nav goes solid after the first screen starts to scroll ---------- */
  var nav = document.getElementById("nav");
  function navState() { nav.classList.toggle("is-solid", window.scrollY > 24); }
  navState();
  window.addEventListener("scroll", navState, { passive: true });

  /* ---------- hero video: pick codec and size from the screen and the connection ---------- */
  function pickHero(video) {
    if (conn && (conn.saveData || /(^|-)2g$/.test(conn.effectiveType || ""))) return null;
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    var box = video.parentElement.getBoundingClientRect();
    var need = Math.max(box.width, box.height * 16 / 9) * dpr;
    var slow = conn && (conn.effectiveType === "3g" || (conn.downlink && conn.downlink < 3));
    var fast = !conn || !conn.downlink || conn.downlink >= 10;
    var size = need > 2200 && fast ? 2160 : need > 900 && !slow ? 1080 : 720;
    var codecs = [
      ["av1", 'video/mp4; codecs="av01.0.12M.08"'],
      ["hevc", 'video/mp4; codecs="hvc1.1.6.L150.B0"'],
      ["h264", 'video/mp4; codecs="avc1.640033"']
    ];
    for (var i = 0; i < codecs.length; i++) {
      if (video.canPlayType(codecs[i][1]) === "probably" || (codecs[i][0] === "h264" && video.canPlayType("video/mp4"))) {
        return "assets/hero/hero-" + size + "-" + codecs[i][0] + ".mp4";
      }
    }
    return null;
  }

  function startHero() {
    var v = document.getElementById("heroVideo");
    if (!v || reduce.matches) return;
    var src = pickHero(v);
    if (!src) return;
    v.src = src;
    v.addEventListener("playing", function () { v.classList.add("is-playing"); }, { once: true });
    var p = v.play();
    if (p && p.catch) p.catch(function () { /* autoplay refused: the poster stays */ });
    // pause when off screen to save battery
    if ("IntersectionObserver" in window) {
      new IntersectionObserver(function (es) {
        es.forEach(function (e) { if (e.isIntersecting) { v.play().catch(function () {}); } else { v.pause(); } });
      }, { threshold: 0.05 }).observe(v);
    }
  }
  // load the video after the page and its poster are done, so it never competes with first paint
  if (document.readyState === "complete") setTimeout(startHero, 200);
  else window.addEventListener("load", function () { setTimeout(startHero, 200); });

  /* ---------- parallax: transform-only, rAF-throttled, media layers only (text never moves) ---------- */
  var layers = [].slice.call(document.querySelectorAll("[data-depth]"));
  var hero = document.querySelector(".hero");
  var ticking = false;
  function parallax() {
    ticking = false;
    var h = hero.offsetHeight, y = window.scrollY;
    if (y > h) return;
    for (var i = 0; i < layers.length; i++) {
      var d = parseFloat(layers[i].getAttribute("data-depth"));
      layers[i].style.transform = "translate3d(0," + (y * d).toFixed(1) + "px,0)";
    }
  }
  function onScroll() { if (!ticking) { ticking = true; requestAnimationFrame(parallax); } }
  // only where the hero is the wide overlay layout; below 1181 px the video sits in the page flow under the text
  var desktop = window.matchMedia("(min-width: 1181px)");
  function bindParallax() {
    window.removeEventListener("scroll", onScroll);
    layers.forEach(function (l) { l.style.transform = ""; });
    if (!reduce.matches && desktop.matches) { window.addEventListener("scroll", onScroll, { passive: true }); parallax(); }
  }
  bindParallax();
  reduce.addEventListener && reduce.addEventListener("change", bindParallax);
  desktop.addEventListener && desktop.addEventListener("change", bindParallax);

  /* ---------- clip cards: load each loop only when it scrolls into view ---------- */
  var cards = [].slice.call(document.querySelectorAll(".clip[data-src]"));
  function playCard(card) {
    if (reduce.matches || (conn && conn.saveData)) return;
    var v = card.querySelector("video");
    if (!v.src) {
      var av1 = v.canPlayType('video/mp4; codecs="av01.0.05M.08"') === "probably";
      v.src = card.getAttribute("data-src") + (av1 ? "-av1.mp4" : "-h264.mp4");
      v.addEventListener("playing", function () { v.classList.add("is-playing"); }, { once: true });
    }
    v.play().catch(function () {});
  }
  if ("IntersectionObserver" in window) {
    var io = new IntersectionObserver(function (es) {
      es.forEach(function (e) {
        if (e.isIntersecting) playCard(e.target);
        else { var v = e.target.querySelector("video"); if (v.src) v.pause(); }
      });
    }, { rootMargin: "200px 0px", threshold: 0.2 });
    cards.forEach(function (c) { io.observe(c); });
  }
})();
