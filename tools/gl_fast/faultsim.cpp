// Stuck-at fault simulation of the gate-level netlist (made by mkfaults.py) against the recorded runs of the blind bench.
// A fault is DETECTED by the first clock at which an output pin differs from the Python model's. The runs are tried in the order given.
//
// usage: faultsim [+lo=N +hi=M | +list=FILE] [+max=CLOCKS] TRACE.txt ...
//   +base=B: the netlist's mask bit 0 is pin B of the full list (mkfaults.py FAULT_PINS=B:..)
//   faults are numbered 2k (pin k stuck at 0) and 2k+1 (pin k stuck at 1), k as in faults.tsv; +max limits each run to its first CLOCKS clocks
//   prints one line per fault:  ID detected RUN CLOCK  |  ID undetected
#include <cstdlib>
#include <cstring>
#include <string>
#include "Vtt_um_protocol_emulator.h"
#include "verilated.h"
#include "trace.h"
typedef Vtt_um_protocol_emulator VTOP;

// returns the clock of the first difference, or 0
static long base = 0;
static uint64_t run(const Trace& tr, uint64_t maxc, long gid) {
  int fid = gid < 0 ? -1 : (int)((((gid >> 1) - base) << 1) | (gid & 1));
  VTOP* top = new VTOP;
  if (fid >= 0) { int k = fid >> 1; if (fid & 1) top->fm1[k >> 5] |= 1u << (k & 31); else top->fm0[k >> 5] |= 1u << (k & 31); }
  int ui = 1 << CSN, uio = 0;
  top->ena = 1; top->ui_in = ui; top->uio_in = uio; top->rst_n = 0; top->clk = 0;
  auto edge = [&]() { top->clk = 0; top->eval(); top->clk = 1; top->eval(); };
  for (int i = 0; i < 10; i++) edge();
  top->rst_n = 1;
  for (int i = 0; i < 5; i++) edge();
  size_t ne = 0, no = 0; Out cur = {0, 0, 0, 0};
  uint64_t n = std::min(tr.cycles, maxc), bad = 0;
  for (uint64_t k = 1; k <= n; k++) {
    while (ne < tr.ev.size() && tr.ev[ne].t <= k - 1) {
      const Ev& e = tr.ev[ne++];
      if (e.kind == 0) ui = (ui & ~(1 << e.a)) | (e.b << e.a);
      else { ui = (ui & ~0x1F) | (e.a & 0x1F); uio = e.b; }
    }
    top->ui_in = ui; top->uio_in = uio; top->clk = 0; top->eval();
    while (no < tr.outs.size() && tr.outs[no].c <= k) cur = tr.outs[no++];
    if ((int)(top->uo_out & 0x7F) != cur.uo || (int)top->uio_out != cur.uio || (int)top->uio_oe != cur.oe) { bad = k; break; }
    top->clk = 1; top->eval();
  }
  top->final(); delete top;
  return bad;
}

int main(int argc, char** argv) {
  Verilated::commandArgs(argc, argv);
  long lo = 0, hi = 0; const char* list = nullptr; uint64_t maxc = ~0ull;
  std::vector<Trace> traces;
  for (int i = 1; i < argc; i++) {
    if (!strncmp(argv[i], "+lo=", 4)) lo = atol(argv[i] + 4);
    else if (!strncmp(argv[i], "+hi=", 4)) hi = atol(argv[i] + 4);
    else if (!strncmp(argv[i], "+list=", 6)) list = argv[i] + 6;
    else if (!strncmp(argv[i], "+base=", 6)) base = atol(argv[i] + 6);
    else if (!strncmp(argv[i], "+max=", 5)) maxc = strtoull(argv[i] + 5, 0, 10);
    else if (argv[i][0] == '+') continue;
    else { Trace t; if (!load_trace(argv[i], t)) { fprintf(stderr, "cannot read %s\n", argv[i]); return 2; } traces.push_back(std::move(t)); }
  }
  std::vector<long> ids;
  if (list) { FILE* f = fopen(list, "r"); long v; while (f && fscanf(f, "%ld", &v) == 1) ids.push_back(v); if (f) fclose(f); }
  else for (long i = lo; i < hi; i++) ids.push_back(i);
  for (long id : ids) {
    int found = -1; uint64_t at = 0;
    for (size_t r = 0; r < traces.size(); r++) {
      uint64_t b = run(traces[r], maxc, id);
      if (b) { found = (int)r; at = b; break; }
    }
    if (id < 0) continue;
    if (found >= 0) printf("%ld detected %d %llu\n", id, found, (unsigned long long)at); else printf("%ld undetected\n", id);
    fflush(stdout);
  }
  return 0;
}
