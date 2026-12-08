/* Playground page: editor, assembler worker client, listing, ISA reference, waveform viewer. */
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var PROGS = window.PW_PROGRAMS, ISA = window.PW_ISA, MEM = window.PW_MEM_WORDS, CLK = window.PW_CLOCK_HZ;
  var byId = {};
  PROGS.forEach(function (p) { byId[p.id] = p; });

  var BLANK = {
    id: "_new", name: "New program (blank starter)", period: 64, words: null,
    src: [
      "; Blink P0: one new level on every tick of thread 0's bit clock.",
      "; Defs: STEP_LO, STEP_HI (the tick-period box fills them in)",
      "",
      "        li   r1, STEP_LO",
      "        csrw r1, STEPL",
      "        ldi  r1, STEP_HI",
      "        csrw r1, STEPH",
      "        ldi  r6, T_RUN",
      "        csrw r6, TCFG           ; start the bit clock",
      "        ldi  r2, 0",
      "loop:",
      "        xori r2, 1",
      "        csrw r2, TOUT           ; takes effect on the next tick",
      "        sync                    ; that tick",
      "        jmp  loop",
      ""
    ].join("\n")
  };

  /* ---------------------------------------------------------------- assembler worker */
  var worker = null, ready = false, nextId = 1, pending = {}, watchdog = null, lastOk = null;
  var simInfo = { present: false, ready: false };

  function setStatus(kind, text) {
    $("dot").className = "dot " + (kind || "");
    $("status").textContent = text;
    $("progress").hidden = kind !== "busy";
  }

  function startWorker() {
    ready = false;
    $("assemble").disabled = true;
    setStatus("busy", "Starting the assembler...");
    try { worker = new Worker("js/asm-worker.js"); }
    catch (e) { setStatus("err", "This browser could not start a web worker: " + e.message); return; }
    worker.onmessage = onWorker;
    worker.onerror = function (ev) {
      setStatus("err", "The assembler worker failed: " + (ev.message || "unknown error") + ". Pyodide is loaded from cdn.jsdelivr.net, so an internet connection is needed the first time.");
    };
    worker.postMessage({ type: "init" });
  }

  function onWorker(ev) {
    var m = ev.data;
    if (m.type === "progress") {
      setStatus("busy", "Step " + m.stage + " of 3: " + m.text + "...");
    } else if (m.type === "fatal") {
      setStatus("err", "Could not start Pyodide: " + m.error + ". The first visit needs an internet connection to cdn.jsdelivr.net.");
      $("progress").hidden = true;
    } else if (m.type === "ready") {
      ready = true;
      $("pyver").textContent = m.pyodide;
      simInfo = m.sim || simInfo;
      updateSimUI();
      $("assemble").disabled = false;
      setStatus("ok", "Assembler ready (pwasm.py on Pyodide " + m.pyodide + ").");
      doAssemble();
    } else if (m.type === "result") {
      var req = pending[m.id];
      if (!req) return;
      delete pending[m.id];
      clearTimeout(watchdog);
      req.done(m);
    } else if (m.type === "simresult") {
      var s = pending[m.id];
      if (!s) return;
      delete pending[m.id];
      s.done(m);
    }
  }

  function request(msg, done, timeoutMs) {
    var id = nextId++;
    msg.id = id;
    pending[id] = { done: done };
    worker.postMessage(msg);
    if (msg.type === "assemble") {
      clearTimeout(watchdog);
      watchdog = setTimeout(function () {
        // an expression that never finishes: restart the worker rather than hang the page
        delete pending[id];
        worker.terminate();
        setStatus("err", "The assembler took longer than " + (timeoutMs / 1000) + " s (an expression that does not finish?). It was restarted.");
        startWorker();
      }, timeoutMs || 8000);
    }
  }

  /* ---------------------------------------------------------------- defines */
  function parseExtra(text) {
    var out = {};
    var parts = text.split(/[,\s]+/).filter(Boolean);
    for (var i = 0; i < parts.length; i++) {
      var m = /^([A-Za-z_]\w*)=(-?(?:0x[0-9a-fA-F]+|0b[01]+|\d+))$/.exec(parts[i]);
      if (!m) throw new Error("\"" + parts[i] + "\" is not NAME=VALUE (VALUE is a number such as 12, 0x1F or 0b101)");
      out[m[1]] = Number(m[2]);
    }
    return out;
  }
  function stepFor(period) { return Math.round(Math.pow(2, 24) / period); }

  function currentDefs() {
    var defs = {}, pe = $("period");
    if (!pe.disabled) {
      var per = parseFloat(pe.value);
      if (!(per >= 1)) throw new Error("tick period must be at least 1 clock");
      var step = stepFor(per);
      if (step < 1 || step > 0xFFFFFF) throw new Error("tick period " + per + " is outside what the 24-bit step can express");
      defs.STEP_LO = step & 0xFFFF;
      defs.STEP_HI = step >> 16;
    }
    var ex = parseExtra($("extra").value);
    for (var k in ex) defs[k] = ex[k];
    return defs;
  }

  function updatePeriodInfo() {
    var el = $("period-info"), pe = $("period"), p = byId[$("prog").value];
    if (pe.disabled) {
      el.textContent = (p && p.id !== "_new" ? "This program does not use the bit-clock step; it waits for pin edges instead." : "") ;
      return;
    }
    var per = parseFloat(pe.value);
    if (!(per >= 1)) { el.textContent = ""; return; }
    var step = stepFor(per), t = per / CLK, txt;
    txt = "STEP = round(2^24 / " + per + ") = " + step + " (STEP_HI = " + (step >> 16) + ", STEP_LO = " + (step & 0xFFFF) + "). At the chip's " + (CLK / 1e6).toFixed(1) + " MHz one tick is " + window.PW_WAVE.fmtTime(t);
    if (p && p.tickNote) {
      txt += " (" + p.tickNote + ")";
      if (p.tickNote === "one bit time") txt += ", " + (+(CLK / per / 1e3).toPrecision(5)) + " kbit/s";
    }
    el.textContent = txt + ". Test-bench defaults, not a protocol's nominal rate.";
  }

  /* ---------------------------------------------------------------- editor */
  var src = $("src"), hl = $("hl"), gutter = $("gutter"), errLine = null;

  function renderEditor() {
    var lines = src.value.split("\n"), h = [], g = [];
    for (var i = 0; i < lines.length; i++) {
      var bad = errLine === i + 1;
      h.push('<span class="row' + (bad ? " bad" : "") + '">' + (ISA.highlightLine(lines[i]) || "&#8203;") + "</span>");
      g.push('<span class="ln' + (bad ? " bad" : "") + '" style="display:block">' + (i + 1) + "</span>");
    }
    hl.innerHTML = h.join("") + '<span style="display:block;height:30px"></span>';
    gutter.innerHTML = g.join("") + '<span style="display:block;height:30px"></span>';
    syncScroll();
  }
  function syncScroll() {
    hl.scrollTop = src.scrollTop; hl.scrollLeft = src.scrollLeft; gutter.scrollTop = src.scrollTop;
  }
  src.addEventListener("scroll", syncScroll);

  var typing = null;
  src.addEventListener("input", function () {
    errLine = null;
    renderEditor();
    $("ed-meta").textContent = "edited";
    clearTimeout(typing);
    typing = setTimeout(doAssemble, 450);
  });

  function gotoLine(n) {
    var lines = src.value.split("\n"), pos = 0;
    for (var i = 0; i < n - 1 && i < lines.length; i++) pos += lines[i].length + 1;
    src.focus();
    src.setSelectionRange(pos, pos + (lines[n - 1] || "").length);
    src.scrollTop = Math.max(0, (n - 4) * 20);
    syncScroll();
  }

  /* ---------------------------------------------------------------- assembling */
  // Mirror of pwasm's first pass: which source line produced which word.
  function mapLines(text) {
    var map = [], labels = {}, n = 0;
    text.split("\n").forEach(function (raw, i) {
      var t = raw.split(/[;#]/, 1)[0].trim(), m;
      while ((m = /^([A-Za-z_]\w*)\s*:\s*(.*)$/.exec(t))) {
        (labels[map.length] = labels[map.length] || []).push(m[1]);
        t = m[2].trim();
      }
      if (!t || t.indexOf(".equ") === 0) return;
      var mn = t.split(/\s+/, 1)[0].toLowerCase();
      var size = mn === "li" ? 2 : 1;
      for (var k = 0; k < size; k++) map.push(i + 1);
      n++;
    });
    return { map: map, labels: labels };
  }

  var gen = 0, lastLines = [];
  function doAssemble() {
    if (!ready) return;
    var defs;
    try { defs = currentDefs(); }
    catch (e) { showError({ error: e.message, kind: "defs" }); return; }
    var text = src.value, my = ++gen, t0 = performance.now();
    setStatus("busy", "Assembling...");
    request({ type: "assemble", src: text, defs: defs }, function (res) {
      if (my !== gen) return;
      var ms = performance.now() - t0;
      if (res.ok) showResult(res, text, defs, ms); else showError(res);
    }, 8000);
  }

  function showError(res) {
    lastOk = null;
    errLine = res.line || null;
    renderEditor();
    var msg = res.error || "unknown error", box = $("errbox"), html = "<b>" + (res.kind === "internal" ? "Assembler exception" : "Error") + ":</b> " + ISA.esc(msg);
    if (res.line) html += ' &nbsp; <button type="button" id="goto-err">Go to line ' + res.line + "</button>";
    if (/not enough values to unpack/.test(msg)) html += "<br><span class=\"small muted\">The assembler expects <code>.equ NAME, expression</code> (with a comma).</span>";
    var nm = /name '(\w+)' is not defined/.exec(msg);
    if (nm) html += "<br><span class=\"small muted\">If <code>" + ISA.esc(nm[1]) + "</code> is meant to be a define, add <code>" + ISA.esc(nm[1]) + "=value</code> in the <code>-D</code> box above.</span>";
    var ov = /program ends at word (\d+), memory holds (\d+)/.exec(msg);
    if (ov) setMeter(+ov[1], +ov[2], true); else clearMeter();
    box.innerHTML = html; box.hidden = false;
    var g = $("goto-err"); if (g) g.addEventListener("click", function () { gotoLine(res.line); });
    setStatus("err", res.line ? "Error on line " + res.line : "Error");
    $("out-meta").textContent = "";
    $("listing").tBodies[0].innerHTML = "";
    $("hexout").textContent = "";
    $("symtab").tBodies[0].innerHTML = "";
  }

  function setMeter(words, cap, over) {
    var pct = Math.min(100, words / cap * 100);
    $("meter-bar").style.width = pct + "%";
    $("meter-bar").className = over ? "full" : "";
    $("meter-txt").innerHTML = "<b>" + words + "</b> of " + cap + " words" + (over ? " (does not fit)" : " (" + (words / cap * 100).toFixed(1) + "% of program memory)");
    $("meter-free").textContent = over ? (words - cap) + " words too many" : (cap - words) + " words free";
  }
  function clearMeter() {
    $("meter-bar").style.width = "0"; $("meter-bar").className = "";
    $("meter-txt").textContent = "No program assembled."; $("meter-free").textContent = "";
  }

  function hex4(w) { return ("0000" + w.toString(16)).slice(-4); }

  function showResult(res, text, defs, ms) {
    errLine = null; renderEditor();
    $("errbox").hidden = true;
    var words = res.words;
    lastOk = { words: words, defs: defs };
    setMeter(words.length, MEM, false);
    var lm = mapLines(text), useMap = lm.map.length === words.length, lines = text.split("\n");
    var rows = [];
    for (var i = 0; i < words.length; i++) {
      var lab = useMap ? lm.labels[i] : null;
      if (lab) rows.push('<tr class="label"><td colspan="4">' + ISA.esc(lab.join(", ")) + ":</td></tr>");
      var ln = useMap ? lm.map[i] : null;
      var srcTxt = ln ? lines[ln - 1].split(/[;#]/, 1)[0].trim() : "";
      rows.push('<tr data-line="' + (ln || "") + '"><td class="a">' + i + '</td><td class="h">' + hex4(words[i]) + '</td><td class="d">' + ISA.esc(ISA.disasm(words[i])) +
        '</td><td class="src">' + (ln ? ISA.esc(srcTxt) + '  <span class="muted">:' + ln + "</span>" : "") + "</td></tr>");
    }
    var tb = $("listing").tBodies[0];
    tb.innerHTML = rows.join("");
    $("hexout").textContent = words.map(hex4).join("\n") + (words.length ? "\n" : "");
    var syms = Object.keys(res.syms).map(function (k) { return [k, res.syms[k]]; });
    syms.sort(function (a, b) { return a[1] - b[1] || (a[0] < b[0] ? -1 : 1); });
    $("symtab").tBodies[0].innerHTML = syms.map(function (s) {
      return "<tr><td>" + ISA.esc(s[0]) + "</td><td>" + s[1] + "</td><td>0x" + (s[1] < 0 ? "-" + (-s[1]).toString(16) : s[1].toString(16)) + "</td></tr>";
    }).join("") || '<tr><td colspan="3" class="muted">no labels or constants</td></tr>';
    $("out-meta").textContent = words.length + " words";
    setStatus("ok", "Assembled " + words.length + " words in " + Math.max(1, Math.round(ms)) + " ms.");
    var p = byId[$("prog").value];
    if (p && p.words && p.words !== words.length && !$("ed-meta").textContent) $("ed-meta").textContent = "size differs from the writeup (" + p.words + ")";
  }

  $("listing").addEventListener("click", function (e) {
    var tr = e.target.closest("tr[data-line]");
    if (tr && tr.dataset.line) gotoLine(+tr.dataset.line);
  });

  /* ---------------------------------------------------------------- tabs, hex export */
  function wireTabs(ids, panes) {
    ids.forEach(function (id, i) {
      $(id).addEventListener("click", function () {
        ids.forEach(function (o, j) { $(o).setAttribute("aria-selected", i === j ? "true" : "false"); $(panes[j]).hidden = i !== j; });
      });
    });
  }
  wireTabs(["tab-listing", "tab-hex", "tab-syms"], ["pane-listing", "pane-hex", "pane-syms"]);
  wireTabs(["rtab-ops", "rtab-csr", "rtab-syn"], ["rpane-ops", "rpane-csr", "rpane-syn"]);

  $("copy-hex").addEventListener("click", function () {
    var t = $("hexout").textContent, b = $("copy-hex");
    var done = function () { b.textContent = "Copied"; setTimeout(function () { b.textContent = "Copy hex"; }, 1200); };
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(t).then(done, function () { selectHex(); });
    else selectHex();
  });
  function selectHex() { var r = document.createRange(); r.selectNodeContents($("hexout")); var s = getSelection(); s.removeAllRanges(); s.addRange(r); }
  $("dl-hex").addEventListener("click", function () {
    var name = ($("prog").value === "_new" ? "program" : $("prog").value) + ".hex";
    var a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([$("hexout").textContent], { type: "text/plain" }));
    a.download = name; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
  });

  /* ---------------------------------------------------------------- ISA reference */
  (function () {
    $("isa-ops").tBodies[0].innerHTML = ISA.OPS.map(function (o) {
      return "<tr><td>" + o[0] + "</td><td>" + o[1] + (o[2] ? " " + ISA.esc(o[2]) : "") + "</td><td>" + ISA.esc(o[3]) + "</td></tr>";
    }).join("");
    $("isa-csr").tBodies[0].innerHTML = ISA.CSRS.map(function (c) {
      return "<tr><td>" + c[0] + "</td><td>" + c[1] + "</td><td><span class=\"muted\">" + c[2] + "</span> " + ISA.esc(c[3]) + "</td></tr>";
    }).join("");
  })();

  /* ---------------------------------------------------------------- program selection */
  function fillProgramList() {
    var sel = $("prog");
    var html = '<option value="_new">' + BLANK.name + "</option>";
    Object.keys(window.PW_CATS).forEach(function (cat) {
      html += '<optgroup label="' + window.PW_CATS[cat] + '">';
      PROGS.filter(function (p) { return p.cat === cat; }).forEach(function (p) {
        html += '<option value="' + p.id + '">' + p.name + " (" + p.words + " words)</option>";
      });
      html += "</optgroup>";
    });
    sel.innerHTML = html;
  }

  function loadProgram(id, keepUrl) {
    var p = id === "_new" ? BLANK : byId[id];
    if (!p) { id = "uart_tx"; p = byId[id]; }
    $("prog").value = id;
    var pe = $("period");
    pe.disabled = p.period == null;
    pe.value = p.period == null ? "" : p.period;
    var ex = p.extra || {}, parts = [];
    Object.keys(ex).forEach(function (k) { parts.push(k + "=" + (ex[k] > 9 ? "0x" + ex[k].toString(16).toUpperCase() : ex[k])); });
    $("extra").value = parts.join(", ");
    $("ed-title").textContent = id === "_new" ? "Source" : "programs/" + id + ".pws";
    $("ed-meta").textContent = "";
    updatePeriodInfo();
    if (!keepUrl) {
      try {
        var u = new URL(location.href);
        if (id === "_new") u.searchParams.delete("prog"); else u.searchParams.set("prog", id);
        history.replaceState(null, "", u);
      } catch (e) { /* ignore */ }
    }
    if (id === "_new") { src.value = BLANK.src; errLine = null; renderEditor(); doAssemble(); return; }
    src.value = "Loading...\n"; renderEditor();
    fetch("programs/" + id + ".pws").then(function (r) {
      if (!r.ok) throw new Error(r.status);
      return r.text();
    }).then(function (t) {
      if ($("prog").value !== id) return;
      src.value = t; errLine = null; renderEditor(); doAssemble();
    }).catch(function (e) {
      src.value = "; could not load programs/" + id + ".pws (" + e + ")\n"; renderEditor();
    });
  }

  $("prog").addEventListener("change", function () { loadProgram(this.value); });
  $("assemble").addEventListener("click", doAssemble);
  var defTimer = null;
  ["period", "extra"].forEach(function (id) {
    $(id).addEventListener("input", function () {
      updatePeriodInfo(); clearTimeout(defTimer); defTimer = setTimeout(doAssemble, 350);
    });
  });
  src.addEventListener("keydown", function (e) {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); doAssemble(); }
  });

  /* ---------------------------------------------------------------- waveform viewer */
  var viewer = new window.PW_WAVE.WaveViewer({ canvas: $("wv-canvas"), chips: $("wv-pins"), readout: $("wv-read") });

  function fillTraceList() {
    var sel = $("trace"), html = '<option value="">(choose a sample)</option>';
    var withTrace = PROGS.filter(function (p) { return p.trace; });
    html += '<optgroup label="Programs">' + withTrace.map(function (p) { return '<option value="' + p.trace + '">' + p.name + "</option>"; }).join("") + "</optgroup>";
    html += '<optgroup label="Multi-thread">' + window.PW_EXTRA_TRACES.map(function (t) { return '<option value="' + t.id + '">' + t.title + "</option>"; }).join("") + "</optgroup>";
    sel.innerHTML = html;
  }
  function msg(text, err) { var m = $("wv-msg"); m.textContent = text || ""; m.className = "wv-msg" + (err ? " err" : ""); }

  function showTrace(data, title) {
    try {
      var d = viewer.load(data);
      $("wv-title").textContent = title || d.title || "";
      $("wv-pull").checked = !!d.pullup;
      msg(d.note ? d.note : "");
      return true;
    } catch (e) {
      msg("Cannot draw this trace: " + e.message, true);
      return false;
    }
  }
  function loadSample(id, keepUrl) {
    if (!id) return;
    $("trace").value = id;
    msg("Loading...");
    fetch("traces/" + id + ".json").then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) { showTrace(d, d.title); })
      .catch(function (e) { msg("Could not load traces/" + id + ".json: " + e.message, true); });
    if (!keepUrl) {
      try { var u = new URL(location.href); u.searchParams.set("trace", id); history.replaceState(null, "", u); } catch (e) { /* ignore */ }
    }
  }
  $("trace").addEventListener("change", function () { loadSample(this.value); });
  $("wv-in").addEventListener("click", function () { viewer.zoomBy(0.5); });
  $("wv-out").addEventListener("click", function () { viewer.zoomBy(2); });
  $("wv-fit").addEventListener("click", function () { viewer.fit(); });
  $("wv-left").addEventListener("click", function () { viewer.panBy(-0.4); });
  $("wv-right").addEventListener("click", function () { viewer.panBy(0.4); });
  $("wv-clear").addEventListener("click", function () { viewer.clearMarks(); });
  $("wv-pull").addEventListener("change", function () { viewer.setPullup(this.checked); });
  $("wv-grid").addEventListener("input", function () { viewer.setGrid(parseFloat(this.value)); });
  $("wv-draw").addEventListener("click", function () { if (showTrace($("wv-text").value, "pasted trace")) $("trace").value = ""; });
  $("wv-file").addEventListener("change", function () {
    var f = this.files && this.files[0]; if (!f) return;
    var r = new FileReader();
    r.onload = function () { $("wv-text").value = r.result; if (showTrace(r.result, f.name)) $("trace").value = ""; };
    r.readAsText(f);
  });
  $("wv-dl").addEventListener("click", function () {
    var t = viewer.toJSON(); if (!t) return;
    var a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([t], { type: "application/json" }));
    a.download = "trace.json"; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
  });

  /* ---------------------------------------------------------------- pwsim hook (see js/sim-glue.js) */
  function updateSimUI() {
    var on = simInfo.present && simInfo.ready;
    ["sim-thread", "sim-cycles", "sim-mbx", "sim-run"].forEach(function (id) { $(id).disabled = !on; });
    $("sim-state").textContent = on ? "pwsim.Chip is loaded. Assemble a program, then simulate it."
      : simInfo.present ? "py/pwsim.py is deployed but the glue in js/sim-glue.js is still a placeholder."
      : "pwsim.py is not part of this build yet.";
  }
  $("sim-run").addEventListener("click", function () {
    if (!lastOk) { msg("Assemble a program without errors first.", true); return; }
    var mbx = [];
    try {
      mbx = $("sim-mbx").value.split(/[,\s]+/).filter(Boolean).map(function (x) {
        var v = Number(x); if (!(v >= 0 && v <= 0xFFFF && v % 1 === 0)) throw new Error("\"" + x + "\" is not a 16-bit word"); return v;
      });
    } catch (e) { msg(e.message, true); return; }
    msg("Simulating...");
    request({ type: "sim", request: { words: lastOk.words, defs: lastOk.defs, thread: +$("sim-thread").value, cycles: +$("sim-cycles").value, mailbox: mbx } }, function (r) {
      if (!r.ok) { msg("Simulation failed: " + r.error, true); return; }
      if (showTrace(r.trace, "simulated: " + $("prog").value)) $("trace").value = "";
    });
  });

  /* ---------------------------------------------------------------- boot */
  fillProgramList();
  fillTraceList();
  var q = new URLSearchParams(location.search);
  var startProg = q.get("prog");
  if (startProg !== "_new" && !byId[startProg]) startProg = "uart_tx";
  loadProgram(startProg, true);
  var startTrace = q.get("trace") || "uart_tx";
  loadSample(startTrace, true);
  startWorker();
  if (location.hash === "#viewer") setTimeout(function () { $("viewer").scrollIntoView(); }, 300);
})();
