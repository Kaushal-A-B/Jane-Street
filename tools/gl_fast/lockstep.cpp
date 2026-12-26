// Random-stimulus run of the chip (RTL or gate-level netlist) that prints a hash of every output pin at every clock.
// Run the same arguments on the RTL build and on the netlist build; the two outputs must be identical, line for line.
//
//   lockstep +seed=S +clocks=N [+mode=rand|fw] [+trace=TRACE.txt] [+rate=R]
//
// rand: the program memory is filled with random instruction words and the host sends random commands (load, run, pin ownership, mailboxes,
//       data memory, reads of registers, PC, status), the input pins change at random.
// fw:   the host frames of a recorded run (a firmware being loaded and used) are played first, as test/test_blind_replay.py plays them, but the input
//       pins change at random instead of as recorded; after the recorded frames the host sends random mailbox words and reads.
// R: mean clocks between changes of an input pin (default 200; each run varies it around that by its seed).
// The stimulus comes from a fixed pseudo-random generator (xorshift64*) seeded by S: it is the same for both builds.
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>
#include "Vtt_um_protocol_emulator.h"
#include "verilated.h"
#include "stim.h"
typedef Vtt_um_protocol_emulator VTOP;

int main(int argc, char** argv) {
  Verilated::commandArgs(argc, argv);
  uint64_t seed = 1, clocks = 1000000; std::string mode = "rand", tracefile; uint32_t rate = 200;
  for (int i = 1; i < argc; i++) {
    if (!strncmp(argv[i], "+seed=", 6)) seed = strtoull(argv[i] + 6, 0, 10);
    else if (!strncmp(argv[i], "+clocks=", 8)) clocks = strtoull(argv[i] + 8, 0, 10);
    else if (!strncmp(argv[i], "+mode=", 6)) mode = argv[i] + 6;
    else if (!strncmp(argv[i], "+trace=", 7)) tracefile = argv[i] + 7;
    else if (!strncmp(argv[i], "+rate=", 6)) rate = atoi(argv[i] + 6);
  }
  Stim st;
  if (!st.init(seed, mode, tracefile, rate)) { fprintf(stderr, "cannot read %s\n", tracefile.c_str()); return 2; }
  VTOP* top = new VTOP;
  int ui = 1 << CSN, uio = 0;
  top->ena = 1; top->ui_in = ui; top->uio_in = uio; top->rst_n = 0; top->clk = 0;
  auto edge = [&]() { top->clk = 0; top->eval(); top->clk = 1; top->eval(); };
  for (int i = 0; i < 10; i++) edge();
  top->rst_n = 1;
  for (int i = 0; i < 5; i++) edge();

  uint64_t h = 1469598103934665603ull, lastv = ~0ull, changes = 0;
  const uint64_t BLOCK = 1u << 20;
  for (uint64_t k = 1; k <= clocks; k++) {
    st.step(k - 1, ui, uio);                // events at t are applied just after clock edge t
    top->ui_in = ui; top->uio_in = uio; top->clk = 0; top->eval();
    uint64_t v = (uint64_t)top->uo_out | ((uint64_t)top->uio_out << 8) | ((uint64_t)top->uio_oe << 16);
    h = (h ^ v) * 1099511628211ull;
    if (v != lastv) { changes++; lastv = v; }
    top->clk = 1; top->eval();
    if ((k & (BLOCK - 1)) == 0) printf("H %llu %016llx\n", (unsigned long long)k, (unsigned long long)h);
  }
  printf("END %llu %016llx %llu output changes\n", (unsigned long long)clocks, (unsigned long long)h, (unsigned long long)changes);
  top->final(); delete top;
  return 0;
}
