/* Pin waveform viewer.

   Input is the trace format of the RTL test bench and of the full-chip model:
     {"clock_hz": N, "changes": [[cycle, uo_out, uio_out, uio_oe], ...]}
   Each record is the state of the chip pins from that cycle on. Optional extra
   keys are read when present: "title", "note", "labels" ({"P0": "TX"}), "pullup" (true to draw a
   released open-drain pin as high).

   Pin mapping (info.yaml): uo_out[6:0] = P0..P6, uo_out[7] = host MISO,
   uio[7:0] = P8..P15 (drawn as Z while its output enable is off).

   Controls: drag to pan, Ctrl or Cmd + wheel (or the buttons, or pinch) to zoom,
   click to place marker A then B, arrow keys and + - 0 when focused. */
(function () {
  var ROW = 36, AXIS_TOP = 30, AXIS_BOT = 22, PAD_X = 10;

  function parseTrace(input) {
    var d = input;
    if (typeof input === "string") {
      try { d = JSON.parse(input); }
      catch (e) { throw new Error("not valid JSON: " + e.message); }
    }
    if (!d || typeof d !== "object" || Array.isArray(d)) throw new Error("expected a JSON object with clock_hz and changes");
    if (!(typeof d.clock_hz === "number" && d.clock_hz > 0)) throw new Error("\"clock_hz\" must be a positive number");
    if (!Array.isArray(d.changes) || !d.changes.length) throw new Error("\"changes\" must be a non-empty array of [cycle, uo_out, uio_out, uio_oe]");
    var prev = -Infinity;
    for (var i = 0; i < d.changes.length; i++) {
      var r = d.changes[i];
      if (!Array.isArray(r) || r.length < 4) throw new Error("changes[" + i + "] must be [cycle, uo_out, uio_out, uio_oe]");
      for (var k = 0; k < 4; k++) {
        if (!(typeof r[k] === "number" && isFinite(r[k]) && r[k] >= 0)) throw new Error("changes[" + i + "][" + k + "] must be a non-negative number");
      }
      if (r[0] < prev) throw new Error("changes[" + i + "]: cycles must not go backwards (" + r[0] + " after " + prev + ")");
      prev = r[0];
    }
    return d;
  }

  var PINS = [];
  for (var b = 0; b < 7; b++) PINS.push({ id: "P" + b, src: "uo", bit: b });
  PINS.push({ id: "MISO", src: "uo", bit: 7, host: true });
  for (b = 0; b < 8; b++) PINS.push({ id: "P" + (8 + b), src: "uio", bit: b });

  // per pin: arrays of start cycles and states (0, 1 or 2 = high impedance)
  function buildSignals(changes) {
    return PINS.map(function (p) {
      var t = [], v = [], last = -1;
      for (var i = 0; i < changes.length; i++) {
        var r = changes[i], s;
        if (p.src === "uo") s = (r[1] >> p.bit) & 1;
        else s = ((r[3] >> p.bit) & 1) ? ((r[2] >> p.bit) & 1) : 2;
        if (s !== last) { t.push(r[0]); v.push(s); last = s; }
      }
      return { pin: p, t: t, v: v, active: v.length > 1 };
    });
  }

  function niceStep(x) {
    if (x <= 1) return 1;
    var mag = Math.pow(10, Math.floor(Math.log10(x)));
    var m = [1, 2, 5, 10];
    for (var i = 0; i < m.length; i++) if (x <= m[i] * mag) return m[i] * mag;
    return 10 * mag;
  }
  function fmtTime(sec) {
    var a = Math.abs(sec);
    if (a === 0) return "0";
    if (a < 1e-6) return +(sec * 1e9).toPrecision(4) + " ns";
    if (a < 1e-3) return +(sec * 1e6).toPrecision(4) + " µs";
    if (a < 1) return +(sec * 1e3).toPrecision(4) + " ms";
    return +sec.toPrecision(4) + " s";
  }
  function bisect(arr, x) { // index of last element <= x, -1 when none
    var lo = 0, hi = arr.length - 1, ans = -1;
    while (lo <= hi) { var mid = (lo + hi) >> 1; if (arr[mid] <= x) { ans = mid; lo = mid + 1; } else hi = mid - 1; }
    return ans;
  }

  function WaveViewer(o) {
    this.canvas = o.canvas; this.chipsEl = o.chips; this.readEl = o.readout;
    this.ctx = this.canvas.getContext("2d");
    this.data = null; this.signals = []; this.visible = {}; this.pullup = false;
    this.t0 = 0; this.cpp = 1; this.start = 0; this.end = 1;
    this.markA = null; this.markB = null; this.hover = null; this.grid = 0;
    this.labelW = 96;
    var self = this;
    this.ptrs = {};
    this.canvas.tabIndex = 0;
    this.canvas.addEventListener("pointerdown", function (e) { self._down(e); });
    this.canvas.addEventListener("pointermove", function (e) { self._move(e); });
    this.canvas.addEventListener("pointerup", function (e) { self._up(e); });
    this.canvas.addEventListener("pointercancel", function (e) { self._up(e, true); });
    this.canvas.addEventListener("pointerleave", function () { if (!Object.keys(self.ptrs).length) { self.hover = null; self.draw(); self._readout(); } });
    this.canvas.addEventListener("wheel", function (e) {
      if (!self.data) return;
      if (e.ctrlKey || e.metaKey) { e.preventDefault(); self.zoomAt(self._px(e), Math.exp(e.deltaY * 0.0025)); }
      else if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) { e.preventDefault(); self.t0 += (e.deltaX || e.deltaY) * self.cpp; self._clamp(); self.draw(); }
    }, { passive: false });
    this.canvas.addEventListener("keydown", function (e) {
      if (!self.data) return;
      var W = self.canvas.clientWidth - self.labelW, k = e.key;
      if (k === "+" || k === "=") self.zoomAt(self.labelW + W / 2, 0.7);
      else if (k === "-" || k === "_") self.zoomAt(self.labelW + W / 2, 1 / 0.7);
      else if (k === "0") self.fit();
      else if (k === "ArrowLeft") { self.t0 -= W * self.cpp * 0.2; self._clamp(); self.draw(); }
      else if (k === "ArrowRight") { self.t0 += W * self.cpp * 0.2; self._clamp(); self.draw(); }
      else return;
      e.preventDefault();
    });
    if (window.ResizeObserver) new ResizeObserver(function () { self.draw(); }).observe(this.canvas.parentNode);
    window.addEventListener("resize", function () { self.draw(); });
    window.addEventListener("themechange", function () { self.draw(); });
  }

  WaveViewer.prototype.load = function (input) {
    var d = parseTrace(input);
    this.data = d;
    this.signals = buildSignals(d.changes);
    this.pullup = !!d.pullup;
    this.labels = d.labels || {};
    var last = d.changes[d.changes.length - 1][0];
    this.start = d.changes[0][0];
    this.end = Math.max(last, this.start + 1);
    this.visible = {};
    var any = false, self = this;
    // the host link's MISO toggles whenever the host polls, so it starts hidden
    this.signals.forEach(function (s) { if (s.active && !s.pin.host) { self.visible[s.pin.id] = true; any = true; } });
    if (!any) this.signals.forEach(function (s) { if (!s.pin.host) self.visible[s.pin.id] = true; });
    this.markA = this.markB = null;
    this._chips();
    this.fit();
    return d;
  };

  WaveViewer.prototype.setPullup = function (v) { this.pullup = !!v; this.draw(); };
  WaveViewer.prototype.setGrid = function (n) { this.grid = n > 0 ? n : 0; this.draw(); };
  WaveViewer.prototype.clearMarks = function () { this.markA = this.markB = null; this.draw(); this._readout(); };
  WaveViewer.prototype.toJSON = function () { return this.data ? JSON.stringify({ clock_hz: this.data.clock_hz, changes: this.data.changes }) : ""; };

  WaveViewer.prototype._label = function (id) { return this.labels && this.labels[id] ? id + " " + this.labels[id] : id; };

  WaveViewer.prototype._chips = function () {
    var self = this, el = this.chipsEl;
    el.innerHTML = "";
    this.signals.forEach(function (s) {
      var b = document.createElement("button");
      b.type = "button"; b.className = "pinchip"; b.textContent = self._label(s.pin.id);
      b.title = (s.pin.src === "uo" ? "uo_out[" : "uio[") + s.pin.bit + "]" + (s.pin.host ? " (host link MISO)" : "") + (s.active ? "" : ", never changes");
      b.setAttribute("aria-pressed", self.visible[s.pin.id] ? "true" : "false");
      b.addEventListener("click", function () {
        self.visible[s.pin.id] = !self.visible[s.pin.id];
        b.setAttribute("aria-pressed", self.visible[s.pin.id] ? "true" : "false");
        self.draw(); self._readout();
      });
      el.appendChild(b);
    });
  };

  WaveViewer.prototype._rows = function () {
    var self = this;
    return this.signals.filter(function (s) { return self.visible[s.pin.id]; });
  };
  WaveViewer.prototype._plotW = function () { return Math.max(this.canvas.clientWidth - this.labelW - PAD_X, 50); };

  WaveViewer.prototype.fit = function () {
    var span = this.end - this.start, pad = span * 0.02 + 2;
    this.t0 = this.start - pad;
    this.cpp = (span + 2 * pad) / this._plotW();
    this.draw(); this._readout();
  };
  WaveViewer.prototype.zoomAt = function (px, f) {
    var c = this.t0 + (px - this.labelW) * this.cpp;
    var plotW = this._plotW(), span = this.end - this.start;
    var maxCpp = Math.max((span * 3) / plotW, 1), minCpp = 1 / 24;
    this.cpp = Math.min(maxCpp, Math.max(minCpp, this.cpp * f));
    this.t0 = c - (px - this.labelW) * this.cpp;
    this._clamp(); this.draw(); this._readout();
  };
  WaveViewer.prototype.zoomBy = function (f) { this.zoomAt(this.labelW + this._plotW() / 2, f); };
  WaveViewer.prototype.panBy = function (frac) { this.t0 += this._plotW() * this.cpp * frac; this._clamp(); this.draw(); };
  WaveViewer.prototype._clamp = function () {
    var vis = this._plotW() * this.cpp, span = this.end - this.start;
    var lo = this.start - vis * 0.9, hi = this.end - vis * 0.1;
    if (hi < lo) hi = lo;
    this.t0 = Math.min(hi, Math.max(lo, this.t0));
  };
  WaveViewer.prototype._px = function (e) { var r = this.canvas.getBoundingClientRect(); return e.clientX - r.left; };
  WaveViewer.prototype._cycleAt = function (px) { return this.t0 + (px - this.labelW) * this.cpp; };

  // ---- pointer handling: drag = pan, tap = marker, two pointers = pinch
  WaveViewer.prototype._down = function (e) {
    if (!this.data) return;
    this.canvas.setPointerCapture(e.pointerId);
    this.ptrs[e.pointerId] = { x: this._px(e), x0: this._px(e), t0: this.t0, moved: false };
    var ids = Object.keys(this.ptrs);
    if (ids.length === 2) {
      var a = this.ptrs[ids[0]], b = this.ptrs[ids[1]];
      this.pinch = { d: Math.abs(a.x - b.x) || 1, cpp: this.cpp, mid: (a.x + b.x) / 2 };
    }
    this.canvas.focus({ preventScroll: true });
  };
  WaveViewer.prototype._move = function (e) {
    if (!this.data) return;
    var px = this._px(e), p = this.ptrs[e.pointerId];
    if (!p) { this.hover = this._cycleAt(px); this.draw(); this._readout(); return; }
    p.x = px;
    var ids = Object.keys(this.ptrs);
    if (ids.length >= 2 && this.pinch) {
      var a = this.ptrs[ids[0]], b = this.ptrs[ids[1]];
      var d = Math.abs(a.x - b.x) || 1, mid = (a.x + b.x) / 2;
      var c = this.t0 + (this.pinch.mid - this.labelW) * this.cpp;
      var maxCpp = Math.max(((this.end - this.start) * 3) / this._plotW(), 1);
      this.cpp = Math.min(maxCpp, Math.max(1 / 24, this.pinch.cpp * this.pinch.d / d));
      this.t0 = c - (mid - this.labelW) * this.cpp;
      this.pinch.mid = mid;
      for (var i = 0; i < ids.length; i++) this.ptrs[ids[i]].moved = true;
      this._clamp(); this.draw(); return;
    }
    if (Math.abs(px - p.x0) > 4) p.moved = true;
    if (p.moved) { this.t0 = p.t0 - (px - p.x0) * this.cpp; this._clamp(); this.canvas.style.cursor = "grabbing"; this.hover = null; this.draw(); }
  };
  WaveViewer.prototype._up = function (e, cancel) {
    var p = this.ptrs[e.pointerId];
    delete this.ptrs[e.pointerId];
    this.pinch = null; this.canvas.style.cursor = "";
    if (!p || cancel) return;
    if (!p.moved) {
      var c = Math.max(this.start, Math.round(this._cycleAt(p.x)));
      if (p.x < this.labelW) return;
      if (this.markA == null || this.markB != null) { this.markA = c; this.markB = null; }
      else this.markB = c;
      this.draw(); this._readout();
    }
    this._readout();
  };

  WaveViewer.prototype._stateAt = function (s, c) {
    var i = bisect(s.t, c);
    return i < 0 ? s.v[0] : s.v[i];
  };

  WaveViewer.prototype._readout = function () {
    if (!this.readEl) return;
    if (!this.data) { this.readEl.textContent = ""; return; }
    var hz = this.data.clock_hz, self = this, html = [];
    function t(c) { return "cycle <b>" + c + "</b> (" + fmtTime(c / hz) + ")"; }
    var at = this.hover != null ? Math.max(this.start, Math.round(this.hover)) : null;
    if (at != null) {
      var vals = this._rows().map(function (s) {
        var v = self._stateAt(s, at);
        return s.pin.id + "=" + (v === 2 ? "Z" : v);
      });
      html.push("cursor " + t(at) + (vals.length ? " &nbsp; " + vals.join(" ") : ""));
    } else html.push("Hover for pin values at a cycle. Tap or click twice to measure.");
    if (this.markA != null) {
      var line = "A " + t(this.markA);
      if (this.markB != null) {
        var dlt = this.markB - this.markA;
        line += " &nbsp; B " + t(this.markB) + " &nbsp; Δ <b>" + dlt + "</b> cycles = " + fmtTime(Math.abs(dlt) / hz);
        if (dlt !== 0) line += " (" + (+(hz / Math.abs(dlt) / 1e3).toPrecision(4)) + " kHz if one period)";
      }
      html.push(line);
    }
    this.readEl.innerHTML = html.join("<br>");
  };

  // ---- drawing
  WaveViewer.prototype.draw = function () {
    var cv = this.canvas, ctx = this.ctx;
    var W = cv.clientWidth || 600;
    var rows = this.data ? this._rows() : [];
    var H = AXIS_TOP + Math.max(rows.length, 1) * ROW + AXIS_BOT;
    var dpr = window.devicePixelRatio || 1;
    if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) {
      cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); cv.style.height = H + "px";
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    this.labelW = W < 520 ? 70 : 96;
    var cs = getComputedStyle(cv);
    var C = {
      bg: cs.getPropertyValue("--wave-bg").trim() || "#fff", grid: cs.getPropertyValue("--wave-grid").trim() || "#ddd",
      hi: cs.getPropertyValue("--wave-hi").trim() || "#06c", z: cs.getPropertyValue("--wave-z").trim() || "#888",
      ink: cs.getPropertyValue("--ink").trim() || "#111", muted: cs.getPropertyValue("--muted").trim() || "#666",
      a: cs.getPropertyValue("--t1").trim() || "#d60", b: cs.getPropertyValue("--t3").trim() || "#93b",
      accent: cs.getPropertyValue("--accent").trim() || "#06c"
    };
    ctx.fillStyle = C.bg; ctx.fillRect(0, 0, W, H);
    ctx.font = "12px ui-monospace, Menlo, Consolas, monospace";
    if (!this.data) {
      ctx.fillStyle = C.muted; ctx.textBaseline = "middle"; ctx.fillText("No trace loaded", 14, H / 2); return;
    }
    var L = this.labelW, R = W - PAD_X, cpp = this.cpp, t0 = this.t0, hz = this.data.clock_hz;
    var c0 = t0, c1 = t0 + (R - L) * cpp;
    var xOf = function (c) { return L + (c - t0) / cpp; };

    // grid and axes
    var step = niceStep(cpp * 90);
    var first = Math.ceil(c0 / step) * step;
    ctx.textBaseline = "alphabetic";
    ctx.strokeStyle = C.grid; ctx.lineWidth = 1; ctx.fillStyle = C.muted; ctx.textAlign = "center";
    ctx.beginPath();
    for (var c = first; c <= c1; c += step) {
      var x = Math.round(xOf(c)) + 0.5;
      if (x < L) continue;
      ctx.moveTo(x, AXIS_TOP - 4); ctx.lineTo(x, H - AXIS_BOT);
    }
    ctx.stroke();
    for (c = first; c <= c1; c += step) {
      x = xOf(c);
      if (x < L + 10 || x > R - 10) continue;
      ctx.fillText(String(c), x, 12);
      ctx.fillText(fmtTime(c / hz), x, H - 6);
    }
    ctx.textAlign = "left"; ctx.fillStyle = C.muted;
    ctx.fillText("cycle", 6, 12); ctx.fillText("time", 6, H - 6);

    // bit-grid overlay from marker A
    if (this.grid > 0 && this.markA != null) {
      ctx.strokeStyle = C.a; ctx.globalAlpha = 0.45; ctx.setLineDash([2, 3]);
      ctx.beginPath();
      var k0 = Math.floor((c0 - this.markA) / this.grid);
      for (var k = k0; this.markA + k * this.grid <= c1; k++) {
        var gx = Math.round(xOf(this.markA + k * this.grid)) + 0.5;
        if (gx >= L && gx <= R) { ctx.moveTo(gx, AXIS_TOP - 4); ctx.lineTo(gx, H - AXIS_BOT); }
        if ((c1 - c0) / this.grid > 4000) break;
      }
      ctx.stroke(); ctx.setLineDash([]); ctx.globalAlpha = 1;
    }

    // signals
    ctx.save();
    ctx.beginPath(); ctx.rect(L, 0, R - L + 1, H); ctx.clip();
    for (var r = 0; r < rows.length; r++) {
      var s = rows[r], yTop = AXIS_TOP + r * ROW + 7, yBot = AXIS_TOP + r * ROW + ROW - 9, yMid = (yTop + yBot) / 2;
      var yOf = function (v) { return v === 1 ? yTop : v === 0 ? yBot : (this.pullup ? yTop : yMid); }.bind(this);
      var i = Math.max(bisect(s.t, c0), 0);
      var prevY = null, prevV = null;
      ctx.lineWidth = 1.6; ctx.lineJoin = "miter";
      for (; i < s.t.length; i++) {
        var xs = Math.max(xOf(s.t[i]), L - 2), xe = i + 1 < s.t.length ? xOf(s.t[i + 1]) : R + 2;
        if (xOf(s.t[i]) > R) break;
        var v = s.v[i], y = yOf(v);
        var zlike = v === 2 && !this.pullup;
        // vertical edge into this segment
        if (prevY != null && prevY !== y) {
          ctx.strokeStyle = (zlike || (prevV === 2 && !this.pullup)) ? C.z : C.hi;
          ctx.beginPath(); ctx.moveTo(xOf(s.t[i]), prevY); ctx.lineTo(xOf(s.t[i]), y); ctx.stroke();
        }
        ctx.strokeStyle = zlike ? C.z : C.hi;
        ctx.setLineDash(zlike ? [4, 3] : []);
        ctx.beginPath(); ctx.moveTo(xs, y); ctx.lineTo(Math.max(xe, xs + 0.5), y); ctx.stroke();
        ctx.setLineDash([]);
        prevY = y; prevV = v;
      }
    }
    ctx.restore();

    // labels
    ctx.textAlign = "right"; ctx.textBaseline = "middle"; ctx.fillStyle = C.ink;
    for (r = 0; r < rows.length; r++) {
      var ym = AXIS_TOP + r * ROW + ROW / 2 - 1;
      ctx.fillText(this._label(rows[r].pin.id), L - 8, ym, L - 12);
      ctx.strokeStyle = C.grid; ctx.beginPath(); ctx.moveTo(0, AXIS_TOP + (r + 1) * ROW - 0.5); ctx.lineTo(W, AXIS_TOP + (r + 1) * ROW - 0.5); ctx.stroke();
    }
    if (!rows.length) { ctx.textAlign = "left"; ctx.fillStyle = C.muted; ctx.fillText("No pin selected", L + 8, AXIS_TOP + ROW / 2); }
    ctx.strokeStyle = C.grid; ctx.beginPath(); ctx.moveTo(L - 0.5, AXIS_TOP - 4); ctx.lineTo(L - 0.5, H - AXIS_BOT); ctx.stroke();

    // cursor and markers
    function vline(cc, col, lab, dash) {
      var xx = Math.round(xOf(cc)) + 0.5;
      if (xx < L || xx > R) return;
      ctx.strokeStyle = col; ctx.lineWidth = 1.2; ctx.setLineDash(dash || []);
      ctx.beginPath(); ctx.moveTo(xx, AXIS_TOP - 4); ctx.lineTo(xx, H - AXIS_BOT); ctx.stroke(); ctx.setLineDash([]);
      if (lab) { ctx.fillStyle = col; ctx.textAlign = "left"; ctx.textBaseline = "alphabetic"; ctx.font = "bold 12px ui-monospace, Menlo, Consolas, monospace"; ctx.fillText(lab, xx + 3, AXIS_TOP + 8); ctx.font = "12px ui-monospace, Menlo, Consolas, monospace"; }
    }
    if (this.hover != null) vline(Math.max(this.start, Math.round(this.hover)), C.muted, null, [3, 3]);
    if (this.markA != null) vline(this.markA, C.accent, "A");
    if (this.markB != null) vline(this.markB, C.a, "B");
    if (this.markA != null && this.markB != null) {
      var xa = xOf(this.markA), xb = xOf(this.markB), lo = Math.max(Math.min(xa, xb), L), hi = Math.min(Math.max(xa, xb), R);
      if (hi > lo) { ctx.fillStyle = C.accent; ctx.globalAlpha = 0.09; ctx.fillRect(lo, AXIS_TOP - 4, hi - lo, H - AXIS_TOP - AXIS_BOT + 4); ctx.globalAlpha = 1; }
    }
  };

  window.PW_WAVE = { WaveViewer: WaveViewer, parseTrace: parseTrace, fmtTime: fmtTime };
})();
