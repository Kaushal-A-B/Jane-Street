/* Landing page: barrel animation, protocol gallery, waveform lightbox. */
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };

  /* ---- barrel rotation: at clock n, stage s holds thread (n - s) mod 4 */
  var clock = 0, timer = null;
  var tokens = document.querySelectorAll("#barrel .token");
  function drawBarrel() {
    tokens.forEach(function (el) {
      var s = +el.dataset.s, t = (((clock - s) % 4) + 4) % 4;
      el.className = "token t" + t;
      el.textContent = "T" + t;
    });
    $("bar-clk").textContent = "clock " + clock;
  }
  $("bar-step").addEventListener("click", function () { clock++; drawBarrel(); });
  $("bar-play").addEventListener("click", function () {
    var on = this.getAttribute("aria-pressed") !== "true";
    this.setAttribute("aria-pressed", on ? "true" : "false");
    this.textContent = on ? "Pause" : "Play";
    clearInterval(timer);
    if (on) timer = setInterval(function () { clock++; drawBarrel(); }, 700);
  });
  if (window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches) { /* stepping stays manual */ }
  drawBarrel();

  /* ---- gallery */
  var P = window.PW_PROGRAMS, cats = window.PW_CATS, filter = "all";
  function esc(s) { return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }

  function chips() {
    var html = '<button class="chip" type="button" data-f="all" aria-pressed="true">All 22</button>';
    Object.keys(cats).forEach(function (k) {
      var n = P.filter(function (p) { return p.cat === k; }).length;
      html += '<button class="chip" type="button" data-f="' + k + '" aria-pressed="false">' + cats[k] + " (" + n + ")</button>";
    });
    html += '<button class="chip" type="button" data-f="wave" aria-pressed="false">With a waveform</button>';
    $("chips").innerHTML = html;
    $("chips").addEventListener("click", function (e) {
      var b = e.target.closest(".chip"); if (!b) return;
      filter = b.dataset.f;
      this.querySelectorAll(".chip").forEach(function (c) { c.setAttribute("aria-pressed", c === b ? "true" : "false"); });
      grid();
    });
  }

  function card(p) {
    var thumb = p.wave
      ? '<button class="thumb" type="button" data-wave="' + p.wave + '" data-name="' + esc(p.name) + '" aria-label="Open the ' + esc(p.name) + ' waveform">' +
        '<img class="invert-dark" src="waves/' + p.wave + '.svg" alt="Pin waveform: ' + esc(p.name) + '" loading="lazy"></button>'
      : '<div class="thumb none">' + (p.cat === "dev" ? "Device emulation: the chip answers a host, no pin diagram drawn yet" : "No waveform diagram drawn yet") + "</div>";
    var acts = '<a class="btn sm" href="playground.html?prog=' + p.id + '">Assemble</a>';
    if (p.trace) acts += '<a class="btn sm" href="playground.html?prog=' + p.id + "&amp;trace=" + p.trace + '#viewer">Pin viewer</a>';
    acts += '<a class="btn sm" href="programs/' + p.id + '.pws">Source</a>';
    return '<article class="pcard" data-cat="' + p.cat + '">' + thumb +
      '<div class="body"><span class="tag">' + cats[p.cat] + '</span>' +
      "<h3>" + esc(p.name) + '<span class="w">' + p.words + " words</span></h3>" +
      "<p>" + esc(p.what) + '</p><div class="acts">' + acts + "</div></div></article>";
  }
  function grid() {
    var list = P.filter(function (p) {
      return filter === "all" || (filter === "wave" ? !!p.wave : p.cat === filter);
    });
    $("gallery-grid").innerHTML = list.map(card).join("");
  }
  chips(); grid();

  /* ---- lightbox */
  var dlg = $("lightbox");
  $("gallery-grid").addEventListener("click", function (e) {
    var b = e.target.closest(".thumb[data-wave]"); if (!b) return;
    $("lb-title").textContent = b.dataset.name;
    var img = $("lb-img");
    img.src = "waves/" + b.dataset.wave + ".svg"; img.alt = "Pin waveform: " + b.dataset.name;
    $("lb-foot").innerHTML = 'Drawn from RTL simulation pin values by <code>tools/waves.py</code> (axis at 35 MHz). <a href="' + img.getAttribute("src") + '">Open the SVG</a>.';
    if (dlg.showModal) dlg.showModal(); else window.open(img.src);
  });
  $("lb-close").addEventListener("click", function () { dlg.close(); });
  dlg.addEventListener("click", function (e) { if (e.target === dlg) dlg.close(); });
})();
