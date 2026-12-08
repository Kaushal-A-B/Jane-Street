/* =====================================================================
 *  HOOK FOR THE FULL-CHIP MODEL  (tools/pwsim.py, branch feat-model)
 * =====================================================================
 *  Not wired yet. This is the only file to change when pwsim.py lands:
 *
 *   1. Copy tools/pwsim.py to docs/site/py/pwsim.py (docs/site/sync.sh does it).
 *   2. Replace the body of pw_sim_run() below with calls to pwsim.Chip and its
 *      trace recorder, and return the recorder's JSON text.
 *   3. Set ready: true.
 *
 *  The worker (asm-worker.js) loads this file, writes py/pwsim.py into Pyodide
 *  when it exists, and runs `python` once. The page then enables the
 *  "Simulate" button in the waveform panel and draws whatever JSON comes back,
 *  in the same format as the bundled sample traces:
 *
 *    {"clock_hz": N, "changes": [[cycle, uo_out, uio_out, uio_oe], ...]}
 *
 *  Request passed to pw_sim_run (JSON text), built in playground.js:
 *    {"words": [...assembled program...], "thread": 0..3, "cycles": N,
 *     "mailbox": [16-bit words sent to the thread's mailbox], "defs": {...}}
 * ===================================================================== */
self.PW_SIM_GLUE = {
  module: "pwsim.py",
  ready: false,
  python: [
    "import json",
    "",
    "def pw_sim_run(request_json):",
    "    req = json.loads(request_json)",
    "    import pwsim                      # py/pwsim.py",
    "    # TODO(feat-model): build pwsim.Chip(), load req['words'] on thread req['thread'],",
    "    # push req['mailbox'] through the host link, run req['cycles'] clocks with the",
    "    # trace recorder attached, and return its JSON text (the format above).",
    "    raise NotImplementedError('pwsim glue is a placeholder: edit js/sim-glue.js')",
    ""
  ].join("\n")
};
