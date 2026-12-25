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
#include "trace.h"
typedef Vtt_um_protocol_emulator VTOP;

static uint64_t rs;
static inline uint64_t rnd() { rs ^= rs >> 12; rs ^= rs << 25; rs ^= rs >> 27; return rs * 2685821657736338717ull; }
static inline uint32_t rn(uint32_t n) { return (uint32_t)((rnd() >> 11) % n); }

static uint32_t random_word(int kind) {
  // instruction word: 5-bit opcode, rd, rs/imm; the weights keep threads running (halt is rare) and use the system registers often
  uint32_t op;
  uint32_t r = rn(100);
  if (r < 12) op = 30 + rn(2);            // csrr, csrw
  else if (r < 22) op = 24 + rn(5);       // jumps and calls
  else if (r < 26) op = 3;                // sync
  else if (r < 28) op = 29;               // wpin
  else if (r < 29) op = 1;                // halt
  else op = rn(32);
  uint32_t rd = rn(8), low = rn(256);
  uint32_t w = (op << 11) | (rd << 8) | low;
  if (op == 30 || op == 31) w = (op << 11) | (rd << 8) | (rn(8) << 5) | rn(31);
  if (op >= 24 && op <= 28 && kind == 0) w = (op << 11) | (rd << 8) | rn(160);   // jump targets inside the program
  return w;
}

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
  rs = seed * 0x9E3779B97F4A7C15ull + 0x1234567ull; for (int i = 0; i < 8; i++) rnd();
  // the input pins' activity of this run: mean gap between changes 1/16 .. 16 times the rate
  uint32_t gap = std::max<uint32_t>(2, rate >> (rn(5))) << rn(5);
  Trace tr; bool fw = (mode == "fw");
  if (fw && !load_trace(tracefile.c_str(), tr)) { fprintf(stderr, "cannot read %s\n", tracefile.c_str()); return 2; }
  // the recorded host frames of the trace: start cycles and words (the trace loader already expanded them to pin events, which are replayed as such)
  std::vector<Ev> hostev;
  for (auto& e : tr.ev) if (e.kind == 0) hostev.push_back(e);        // CSN, SCK, MOSI changes of the recorded frames
  size_t hi = 0; uint64_t host_end = 0;
  if (!hostev.empty()) host_end = hostev.back().t + 8;

  VTOP* top = new VTOP;
  int ui = 1 << CSN, uio = 0;
  top->ena = 1; top->ui_in = ui; top->uio_in = uio; top->rst_n = 0; top->clk = 0;
  auto edge = [&]() { top->clk = 0; top->eval(); top->clk = 1; top->eval(); };
  for (int i = 0; i < 10; i++) edge();
  top->rst_n = 1;
  for (int i = 0; i < 5; i++) edge();

  // generated host frames: a queue of (start offset, word)
  uint64_t frame_start = 0; uint32_t frame_word = 0; bool in_frame = false; uint64_t next_frame = fw ? host_end + 400 : 100;
  int wri_left = 0, wri_addr = 0; int stage = 0;
  uint64_t h = 1469598103934665603ull, lastv = ~0ull, changes = 0;
  const uint64_t BLOCK = 1u << 20;
  for (uint64_t k = 1; k <= clocks; k++) {
    uint64_t t = k - 1;                     // events at t are applied just after clock edge t
    if (fw && hi < hostev.size()) {
      while (hi < hostev.size() && hostev[hi].t <= t) { const Ev& e = hostev[hi++]; ui = (ui & ~(1 << e.a)) | (e.b << e.a); }
    } else {
      if (!in_frame && t >= next_frame) {
        // choose the next command
        uint32_t cmd, addr = 0, w = 0;
        if (wri_left > 0) { cmd = 0x01; addr = wri_addr++; w = random_word(rn(4) ? 0 : 1); wri_left--; }
        else {
          uint32_t r = rn(100);
          if (!fw && stage == 0) { wri_left = 40 + rn(121); wri_addr = 0; stage = 1; cmd = 0x04; addr = 0; w = 0; }
          else if (r < 6) { wri_left = 1 + rn(160); wri_addr = rn(160); cmd = 0x01; addr = wri_addr++; w = random_word(rn(4) ? 0 : 1); wri_left--; }
          else if (r < 14) { cmd = 0x03; w = rn(16); }
          else if (r < 20) { cmd = 0x05; addr = rn(2); w = rn(65536); }
          else if (r < 32) { cmd = 0x06; addr = rn(4); w = rn(65536); }
          else if (r < 44) { cmd = 0x07; addr = rn(4); }
          else if (r < 52) { cmd = 0x08; }
          else if (r < 62) { cmd = 0x09; addr = rn(32); }
          else if (r < 68) { cmd = 0x0A; addr = rn(4); }
          else if (r < 72) { cmd = 0x0B; }
          else if (r < 76) { cmd = 0x0C; addr = rn(4); w = rn(160); }
          else if (r < 80) { cmd = 0x04; w = rn(16); }
          else if (r < 90) { cmd = 0x0D; addr = rn(256); w = rn(65536); }
          else if (r < 95) { cmd = 0x0E; addr = rn(256); }
          else if (r < 98) { cmd = 0x0F; w = rn(2); }
          else { cmd = rn(16); addr = rn(256); w = rn(65536); }
        }
        frame_word = (cmd << 24) | (addr << 16) | (w & 0xFFFF);
        in_frame = true; frame_start = t;
      }
      if (in_frame) {
        uint64_t o = t - frame_start;
        if (o == 0) ui &= ~(1 << CSN);
        else if (o >= 4 && o < 388) {
          uint64_t q = (o - 4) % 12, i = (o - 4) / 12;
          if (q == 0) { ui = (ui & ~(1 << MOSI)) | (((frame_word >> (31 - i)) & 1) << MOSI); ui &= ~(1 << SCK); }
          else if (q == 6) ui |= 1 << SCK;
        }
        else if (o == 388) ui &= ~(1 << SCK);
        else if (o == 392) ui |= 1 << CSN;
        else if (o == 399) { in_frame = false; next_frame = t + 1 + (rn(3) == 0 ? rn(4000) : rn(40)); }
      }
    }
    // the other input pins
    if (rn(gap) == 0) { int b = rn(13); if (b < 5) ui ^= 1 << b; else uio ^= 1 << (b - 5); }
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
