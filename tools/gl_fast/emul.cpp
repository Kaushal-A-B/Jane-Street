// A recorded I2C master played against the chip as the slave, with the bus closed in the simulation: the line the chip sees on SDA is the
// recording's master level AND NOT the chip pulling the line low (open drain), as on a real bus. Writes what happened on the bus.
//
//   emul SCENARIO.txt OUT.txt
// SCENARIO: F cycle cmd addr wdata (host frames, as in the run dumps) | W cycle scl sda (what the master drives from that clock on) | C cycles | M 1 (push-pull)
// The line is open drain by default (the level is the master's AND NOT the chip's pull-down). After `M 1` it is push-pull with a pull-up: the chip's level
// when it enables its output, the master's (1 when it lets go) when it does not.
// OUT: one line per change of the bus or of the chip's drive:  clock scl sda_bus drive   (drive = 1 when the chip holds SDA low (open drain) or drives it (push-pull))
// SCL is uio[0] and SDA uio[1], as in programs/i2c_eeprom_slave.pws.
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <vector>
#include <algorithm>
#include "Vtt_um_protocol_emulator.h"
#include "verilated.h"
#include "trace.h"
typedef Vtt_um_protocol_emulator VTOP;

int main(int argc, char** argv) {
  Verilated::commandArgs(argc, argv);
  if (argc < 3) return 2;
  FILE* f = fopen(argv[1], "r");
  if (!f) return 2;
  struct Fr { uint64_t c; int cmd, addr, w; };
  std::vector<Fr> frames; std::vector<Ev> ev; uint64_t cycles = 0; int pushpull = 0;
  char tag;
  while (fscanf(f, " %c", &tag) == 1) {
    unsigned long long c; int a, b, d, w;
    if (tag == 'C') { if (fscanf(f, "%llu", &c) == 1) cycles = c; }
    else if (tag == 'F') { if (fscanf(f, "%llu %d %d %d", &c, &a, &b, &w) == 4) frames.push_back({c, a, b, w}); }
    else if (tag == 'M') { int m; if (fscanf(f, "%d", &m) == 1) pushpull = m; }
    else if (tag == 'W') { if (fscanf(f, "%llu %d %d", &c, &a, &b) == 3) ev.push_back({c, 3, a, b}); }
  }
  fclose(f);
  uint64_t t = 0;
  for (auto& fr : frames) {
    uint64_t s = std::max<uint64_t>(fr.c, t);
    uint32_t word = ((uint32_t)fr.cmd << 24) | ((uint32_t)fr.addr << 16) | (fr.w & 0xFFFF);
    ev.push_back({s, 0, CSN, 0});
    for (int i = 0; i < 32; i++) {
      ev.push_back({s + 4 + 12 * i, 0, MOSI, (int)((word >> (31 - i)) & 1)});
      ev.push_back({s + 4 + 12 * i, 0, SCK, 0});
      ev.push_back({s + 10 + 12 * i, 0, SCK, 1});
    }
    ev.push_back({s + 388, 0, SCK, 0});
    ev.push_back({s + 392, 0, CSN, 1});
    t = s + 400;
  }
  std::stable_sort(ev.begin(), ev.end(), [](const Ev& x, const Ev& y) { return x.t < y.t; });
  VTOP* top = new VTOP;
  int ui = 1 << CSN, m_scl = 1, m_sda = 1;
  top->ena = 1; top->ui_in = ui; top->uio_in = 3; top->rst_n = 0; top->clk = 0;
  auto edge = [&]() { top->clk = 0; top->eval(); top->clk = 1; top->eval(); };
  for (int i = 0; i < 10; i++) edge();
  top->rst_n = 1;
  for (int i = 0; i < 5; i++) edge();
  FILE* out = fopen(argv[2], "w");
  size_t ne = 0; int ls = -1, ld = -1, lp = -1;
  for (uint64_t k = 1; k <= cycles; k++) {
    while (ne < ev.size() && ev[ne].t <= k - 1) {
      const Ev& e = ev[ne++];
      if (e.kind == 0) ui = (ui & ~(1 << e.a)) | (e.b << e.a);
      else { m_scl = e.a; m_sda = e.b; }
    }
    top->ui_in = ui; top->clk = 0;
    top->uio_in = (m_scl & 1) | (m_sda << 1); top->eval();
    { static int psck = 0, pcsn = 1; static uint32_t rx = 0; static int nb = 0;
      int sck = (ui >> SCK) & 1, csn = (ui >> CSN) & 1;
      if (sck && !psck) { rx = (rx << 1) | ((top->uo_out >> 7) & 1); nb++; }
      if (csn && !pcsn) { if (getenv("EMUL_DEBUG")) fprintf(stderr, "frame rx %08x (%d bits) at clk %llu\n", rx, nb, (unsigned long long)k); rx = 0; nb = 0; }
      psck = sck; pcsn = csn; }
    static int lastuo = -1; if ((int)top->uo_out != lastuo) { lastuo = top->uo_out; }
    static int lastoe = -1; if ((int)top->uio_oe != lastoe) { lastoe = top->uio_oe; if (getenv("EMUL_DEBUG")) fprintf(stderr, "clk %llu uio_oe=%02x uio_out=%02x\n", (unsigned long long)k, lastoe, (int)top->uio_out); }
    int oe1 = (top->uio_oe >> 1) & 1, out1 = (top->uio_out >> 1) & 1;
    int pull = pushpull ? oe1 : ((oe1 && !out1) ? 1 : 0);
    int sda = pushpull ? (oe1 ? out1 : m_sda) : (m_sda & !pull);
    top->uio_in = (m_scl & 1) | (sda << 1); top->eval();
    if (m_scl != ls || sda != ld || pull != lp) { fprintf(out, "%llu %d %d %d\n", (unsigned long long)k, m_scl, sda, pull); ls = m_scl; ld = sda; lp = pull; }
    top->clk = 1; top->eval();
  }
  fclose(out);
  top->final(); delete top;
  return 0;
}
