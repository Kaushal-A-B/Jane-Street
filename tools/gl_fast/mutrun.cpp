// One binary for the fast mutation campaign: stage 1 (recorded runs against the model's outputs) and stage 2 (random stimulus, hash of the pins).
//   mutrun replay TRACE.txt ...          see replay.cpp
//   mutrun lockstep +seed=S +clocks=N ... see lockstep.cpp
#include <cstring>
#define main replay_main
#include "replay.cpp"
#undef main
#define main lockstep_main
#include "lockstep.cpp"
#undef main
int main(int argc, char** argv) {
  if (argc < 2) return 2;
  if (!strcmp(argv[1], "replay")) return replay_main(argc - 1, argv + 1);
  return lockstep_main(argc - 1, argv + 1);
}
