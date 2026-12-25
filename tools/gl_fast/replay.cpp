// Replay of a recorded run of the blind bench on a Verilator model of the chip (the RTL or the gate-level netlist), comparing the
// output pins with the Python model's at every clock. Same stimulus as test/test_blind_replay.py: the host link frames of
// test/pwtb.py (400 clocks each) and the changes of the input pins, all applied just after a clock edge.
//
// usage: replay DUMP.txt [DUMP2.txt ...]       exit status 0 if every run agrees at every clock
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>
#include <algorithm>
#include "Vtt_um_protocol_emulator.h"
typedef Vtt_um_protocol_emulator VTOP;
#include "verilated.h"

#include "trace.h"

int main(int argc, char** argv) {
  Verilated::commandArgs(argc, argv);
  int bad_runs = 0;
  uint64_t total = 0;
  bool stop_first = false;                 // +stop: end a run at its first difference (the mutation campaign does not need the rest)
  for (int ai = 1; ai < argc; ai++) if (!strcmp(argv[ai], "+stop")) stop_first = true;
  for (int ai = 1; ai < argc; ai++) {
    if (argv[ai][0] == '+') continue;
    Trace tr;
    if (!load_trace(argv[ai], tr)) { fprintf(stderr, "cannot open %s\n", argv[ai]); return 2; }
    uint64_t cycles = tr.cycles;
    const std::vector<Ev>& ev = tr.ev; const std::vector<Out>& outs = tr.outs;

    VTOP* top = new VTOP;
    int ui = 1 << CSN, uio = 0;
    top->ena = 1; top->ui_in = ui; top->uio_in = uio; top->rst_n = 0; top->clk = 0;
    auto edge = [&]() { top->clk = 0; top->eval(); top->clk = 1; top->eval(); };
    for (int i = 0; i < 10; i++) edge();
    top->rst_n = 1;
    for (int i = 0; i < 5; i++) edge();
    size_t ne = 0, no = 0; Out cur = {0, 0, 0, 0};
    uint64_t nbad = 0, first = 0; int ob_uo = 0, ob_uio = 0, ob_oe = 0;
    uint64_t changes = 0;
    for (uint64_t k = 1; k <= cycles; k++) {
      while (ne < ev.size() && ev[ne].t <= k - 1) {
        const Ev& e = ev[ne++];
        if (e.kind == 0) ui = (ui & ~(1 << e.a)) | (e.b << e.a);
        else { ui = (ui & ~0x1F) | (e.a & 0x1F); uio = e.b; }
      }
      top->ui_in = ui; top->uio_in = uio; top->clk = 0; top->eval();
      int uo = top->uo_out & 0x7F, uo2 = top->uio_out, oe = top->uio_oe;
      while (no < outs.size() && outs[no].c <= k) { cur = outs[no++]; }
      if (uo != cur.uo || uo2 != cur.uio || oe != cur.oe) {
        if (!nbad) { first = k; fprintf(stderr, "  first difference at clock %llu: model uo=%02x uio=%02x oe=%02x, chip uo=%02x uio=%02x oe=%02x\n", (unsigned long long)k, cur.uo, cur.uio, cur.oe, uo, uo2, oe); }
        nbad++;
        if (stop_first) { cycles = k; break; }
      }
      if (uo != ob_uo || uo2 != ob_uio || oe != ob_oe) { changes++; ob_uo = uo; ob_uio = uo2; ob_oe = oe; }
      top->clk = 1; top->eval();
    }
    total += cycles;
    if (nbad) { bad_runs++; printf("%s: DIFFERS at %llu of %llu clocks, first at %llu\n", argv[ai], (unsigned long long)nbad, (unsigned long long)cycles, (unsigned long long)first); }
    else printf("%s: agrees at all %llu clocks, %llu output changes\n", argv[ai], (unsigned long long)cycles, (unsigned long long)changes);
    fflush(stdout);
    top->final(); delete top;
    if (stop_first && nbad) break;
  }
  printf("TOTAL %llu clocks, %d runs differ\n", (unsigned long long)total, bad_runs);
  return bad_runs ? 1 : 0;
}
