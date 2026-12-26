# Blind-test firmware replayed on the gate-level netlist

The equivalence proof ([equivalence.md](equivalence.md)) says the submitted netlist computes the same as the RTL for every input. This is the other kind of evidence,
that a reader can see: the firmware of the blind protocols is run **on the netlist** and compared with the model **at every clock**.

For each of 34 protocols (one recorded run each, the shortest; the 34 are the shortest of the 53 blind protocols whose model runs were at hand), the host frames and input-pin changes the Python model saw are played into
the Icarus simulation of the netlist of the final layout (the `tt_submission` artifact of the `gds` run for commit `1a4ebd1`, which has the same netlist as every later commit),
and the output pins must equal the model's at every clock (`blind/gl_replay.sh`, the test is `test/test_blind_replay.py` with `GATES=yes`). Any output bit that reads X or Z fails the run.

**Result: all 34 agree at every clock: 6,411,041 clocks and 84,629 output changes.**

| Protocol | Clocks | Output changes |
|---|---|---|
| ook_oregon | 583,500 | 842 |
| usb_request | 557,130 | 3,131 |
| qi | 460,220 | 1,548 |
| usb_power_delivery | 450,700 | 1,986 |
| jtag_stm32 | 418,300 | 2,181 |
| jtag_ejtag | 324,700 | 1,565 |
| pca9571 | 314,300 | 726 |
| sda2506 | 278,700 | 95 |
| ir_rc6 | 248,300 | 265 |
| mxc6225xu | 242,700 | 558 |
| adns5020 | 235,700 | 1,043 |
| miller | 219,940 | 328 |
| ac97 | 219,100 | 54,090 |
| em4305 | 215,600 | 5,770 |
| t55xx | 193,520 | 4,377 |
| dsi | 186,700 | 218 |
| tlc5620 | 111,700 | 352 |
| nes_gamepad | 111,100 | 237 |
| lpc | 108,700 | 253 |
| arm_itm | 104,140 | 876 |
| maple_bus | 102,200 | 816 |
| ieee488 | 85,580 | 263 |
| tdm_audio | 77,800 | 1,035 |
| z80 | 76,900 | 739 |
| mcs48 | 74,200 | 388 |
| gpib | 70,300 | 199 |
| seven_segment | 51,448 | 49 |
| em4100 | 49,708 | 201 |
| amulet_ascii | 47,140 | 24 |
| ook | 43,644 | 208 |
| rc_encode | 42,892 | 51 |
| morse | 37,639 | 39 |
| arm_tpiu | 34,620 | 122 |
| arm_etmv3 | 32,220 | 54 |

## Update: the fast netlist engine (Verilator), 116 runs and 1.9 billion random clocks

The Icarus run above stopped at 34 protocols because it runs 150 clocks a second. [`tools/gl_fast`](../tools/gl_fast/README.md) simulates the same netlist (the `tt_submission` netlist of the
submitted layout, zero delay, the IHP cell models rewritten for Verilator by `mkcells.py`) at about 150,000 clocks a second. With it:

| | Runs | Clocks | Result |
|---|---|---|---|
| Recorded runs of the blind bench (108) and the held-out round (8), host frames and input pins played into the netlist, outputs compared with the Python model at every clock | 116 | 83,967,429 | **all agree at every clock** (268,100 output changes in the 108 blind runs) |
| Lockstep soak, RTL build against netlist build on identical stimulus (hash of every output pin at every clock): 40 random programs and host commands, 116 host-frame sets of the recorded runs with random input pins; 12,000,000 clocks each | 156 | 1,872,000,000 | **all 156 identical** (`gl_data/soak_results.tsv`) |

Verilator is two-valued, so the X of the unwritten word in `tdm_audio` reads 0 here and that run needs no exception. The same replay runs on the RTL in the `fastsim` job of CI, and on the netlist in the
`gl_fast` job of the `gds` workflow (a shorter soak, `tools/gl_fast/ci_jobs.txt`). These two are zero-delay: they say the placed logic is the logic. The run with the layout's own cell and wire delays (three corners, 15 ns clock, plus a control that must fail and does) is [delay-sim.md](delay-sim.md).

## How it was run, and two things to know

- **The cell models needed a patch to simulate.** The IHP standard-cell models drive their flip-flops through wires `delayed_CLK`, `delayed_D`, ... that a `$setuphold` check is meant to
  drive; Icarus does not, so every flip-flop reads X and the whole chip is X. `blind/gl_prepare.py` copies the PDK models and adds `assign delayed_X = X;` to each (zero delay, the same
  function). The netlist is untouched. This is a functional gate-level simulation: **there are no cell or wire delays**, so it shows the logic of the placed design, not its timing (timing is
  the static analysis of the `gds` job).
- **One protocol has an undefined bit, named and allowed.** In `tdm_audio` the firmware reads one data-memory word past the samples the host wrote, for a dummy bit the protocol does not use.
  The model reads an unwritten word as 0; the gate-level memory model gives X. Output bit `uo_out[3]` is X for two stretches of 50 clocks, and with those bits read as 0 the run agrees with
  the model at all 77,800 clocks. It is named in the run (`BLIND_X_ALLOW=uo_out=0x8`) and reported; nothing else is allowed anywhere.
- **In the Icarus run, the other 19 of those 53 were not replayed** (the fast engine above does replay all of them): their shortest run is longer than the time we gave this (the gate-level simulation runs at about 150 clocks per second per core; these 34
  total 6.4 million clocks, about four hours on three cores). Which 34: the shortest runs, taken in order until the budget was used up; nothing was chosen for being easy.
- Not part of CI (hours), unlike the proof. To repeat: fetch the `tt_submission` artifact of a `gds` run, copy its `.v` to `test/gate_level_netlist.v`, build the model tree with
  `blind/gl_prepare.py`, set `PDK_ROOT`, and run `blind/gl_replay.sh JOBFILE OUTDIR` on lines of `name dump.json` written by `blind/harness.py` (`BLIND_DUMP=prefix`).
