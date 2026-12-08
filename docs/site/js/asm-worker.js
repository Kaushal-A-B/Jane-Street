/* Web worker that runs tools/pwasm.py, unmodified, under Pyodide.
   The copy served from py/pwasm.py is byte-identical to tools/pwasm.py
   (docs/site/sync.sh refreshes it).

   Messages in:   {type:"init"}  {type:"assemble", id, src, defs}  {type:"sim", id, request}
   Messages out:  {type:"progress", stage, text}  {type:"ready", pyodide, sim}  {type:"fatal", error}
                  {type:"result", id, ok, words, syms, error, line}  {type:"simresult", id, ok, trace, error} */

var PYODIDE_VERSION = "0.27.7";   // pinned
var PYODIDE_BASE = "https://cdn.jsdelivr.net/pyodide/v" + PYODIDE_VERSION + "/full/";

var py = null, runAsm = null, runSim = null;

function post(m) { self.postMessage(m); }

async function init() {
  try {
    post({ type: "progress", stage: 1, text: "Downloading the Python runtime (Pyodide " + PYODIDE_VERSION + ")" });
    importScripts(PYODIDE_BASE + "pyodide.js");
    post({ type: "progress", stage: 2, text: "Starting Python" });
    py = await loadPyodide({ indexURL: PYODIDE_BASE });
    post({ type: "progress", stage: 3, text: "Loading pwasm.py" });
    var resp = await fetch("../py/pwasm.py", { cache: "no-cache" });
    if (!resp.ok) throw new Error("could not fetch py/pwasm.py (" + resp.status + ")");
    py.FS.writeFile("/home/pyodide/pwasm.py", await resp.text());
    py.runPython([
      "import sys, json",
      "sys.path.insert(0, '/home/pyodide')",
      "import pwasm",
      "_builtin = set(pwasm.CSRS) | set(pwasm.TCFG)",
      "",
      "def _first_bad_line(src, defs):",
      "    # an exception that is not an AsmError (for example a malformed .equ) carries no",
      "    # line number; the first prefix of the file that raises it is the offending line",
      "    lines = src.splitlines()",
      "    for k in range(1, len(lines) + 1):",
      "        try:",
      "            pwasm.assemble('\\n'.join(lines[:k]), dict(defs))",
      "        except pwasm.AsmError:",
      "            pass",
      "        except Exception:",
      "            return k",
      "    return None",
      "",
      "def pw_assemble(request_json):",
      "    req = json.loads(request_json)",
      "    src, defs = req['src'], req['defs']",
      "    try:",
      "        words, syms = pwasm.assemble(src, dict(defs))",
      "        user = {k: v for k, v in syms.items() if k not in _builtin and k not in defs}",
      "        return json.dumps({'ok': True, 'words': words, 'syms': user})",
      "    except pwasm.AsmError as e:",
      "        return json.dumps({'ok': False, 'error': str(e), 'kind': 'asm'})",
      "    except Exception as e:",
      "        return json.dumps({'ok': False, 'error': type(e).__name__ + ': ' + str(e), 'kind': 'internal',",
      "                           'line': _first_bad_line(src, defs)})",
      ""
    ].join("\n"));
    runAsm = py.globals.get("pw_assemble");

    // optional full-chip model: only when py/pwsim.py is deployed
    var sim = { present: false, ready: false };
    try {
      importScripts("sim-glue.js");
      var r = await fetch("../py/pwsim.py", { cache: "no-cache" });
      if (r.ok) {
        py.FS.writeFile("/home/pyodide/pwsim.py", await r.text());
        py.runPython(self.PW_SIM_GLUE.python);
        runSim = py.globals.get("pw_sim_run");
        sim = { present: true, ready: !!self.PW_SIM_GLUE.ready };
      }
    } catch (e) { /* no model in this build */ }
    post({ type: "ready", pyodide: PYODIDE_VERSION, sim: sim });
  } catch (e) {
    post({ type: "fatal", error: String((e && e.message) || e) });
  }
}

self.onmessage = function (ev) {
  var m = ev.data;
  if (m.type === "init") { init(); return; }
  if (m.type === "assemble") {
    try {
      var out = JSON.parse(runAsm(JSON.stringify({ src: m.src, defs: m.defs })));
      out.type = "result"; out.id = m.id;
      if (!out.ok && out.line == null) {
        var mm = /^(?:line )?(\d+):/.exec(out.error || "");
        if (mm) out.line = +mm[1];
      }
      post(out);
    } catch (e) {
      post({ type: "result", id: m.id, ok: false, error: "assembler crashed: " + e, kind: "internal" });
    }
  } else if (m.type === "sim") {
    try {
      var tr = runSim(JSON.stringify(m.request));
      post({ type: "simresult", id: m.id, ok: true, trace: tr });
    } catch (e) {
      post({ type: "simresult", id: m.id, ok: false, error: String((e && e.message) || e).split("\n").slice(-2).join(" ") });
    }
  }
};
