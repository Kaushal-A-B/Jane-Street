// A recorded run of the blind bench (see export_dump.py), turned into the stimulus for the chip's pins and the model's expected outputs.
#pragma once
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <vector>

struct Ev { uint64_t t; int kind; int a; int b; };   // kind 0: ui bit a := b;  kind 2: ui bits 0..4 := a and uio := b
struct Out { uint64_t c; int uo, uio, oe; };
struct Trace {
  const char* name = "";
  uint64_t cycles = 0;
  std::vector<Ev> ev;      // in time order; an event at t is applied just after clock edge t
  std::vector<Out> outs;   // the model's outputs on every change
};

static const int SCK = 5, MOSI = 6, CSN = 7;

// frames of test/pwtb.py: 400 clocks each, a frame starts at max(its cycle, the end of the previous frame)
inline bool load_trace(const char* path, Trace& tr) {
  FILE* f = fopen(path, "r");
  if (!f) return false;
  tr.name = path;
  struct Fr { uint64_t c; int cmd, addr, w; };
  std::vector<Fr> frames;
  char tag;
  while (fscanf(f, " %c", &tag) == 1) {
    unsigned long long c; int a, b, d, w;
    if (tag == 'C') { if (fscanf(f, "%llu", &c) == 1) tr.cycles = c; }
    else if (tag == 'F') { if (fscanf(f, "%llu %d %d %d", &c, &a, &b, &w) == 4) frames.push_back({c, a, b, w}); }
    else if (tag == 'I') { if (fscanf(f, "%llu %d %d", &c, &a, &b) == 3) tr.ev.push_back({c, 2, a, b}); }
    else if (tag == 'O') { if (fscanf(f, "%llu %d %d %d", &c, &a, &b, &d) == 4) tr.outs.push_back({c, a, b, d}); }
  }
  fclose(f);
  uint64_t t = 0;
  for (auto& fr : frames) {
    uint64_t s = std::max<uint64_t>(fr.c, t);
    uint32_t word = ((uint32_t)fr.cmd << 24) | ((uint32_t)fr.addr << 16) | (fr.w & 0xFFFF);
    tr.ev.push_back({s, 0, CSN, 0});
    for (int i = 0; i < 32; i++) {
      tr.ev.push_back({s + 4 + 12 * i, 0, MOSI, (int)((word >> (31 - i)) & 1)});
      tr.ev.push_back({s + 4 + 12 * i, 0, SCK, 0});
      tr.ev.push_back({s + 10 + 12 * i, 0, SCK, 1});
    }
    tr.ev.push_back({s + 388, 0, SCK, 0});
    tr.ev.push_back({s + 392, 0, CSN, 1});
    t = s + 400;
  }
  std::stable_sort(tr.ev.begin(), tr.ev.end(), [](const Ev& x, const Ev& y) { return x.t < y.t; });
  return true;
}
