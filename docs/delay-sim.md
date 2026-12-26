# Delay-annotated simulation of the submitted netlist

Every other gate-level run in this repository is zero-delay: it shows that the placed logic is the logic, not that it works with the delays of the placed wires and cells.
This is the run that puts the delays in. The netlist is `test/gate_level_netlist.v` (identical, byte for byte, to the `final/nl` netlist of the layout run), annotated with the
SDF files that the layout flow wrote for its three corners (`final/sdf/` of the `GDS_logs` artifact of the `gds` run of commit `15df055`: 71,178 wire delays and 104,563 cell
delays in each file). Tools and method: [`tools/sdf_sim`](../tools/sdf_sim/README.md).

The bench runs the chip at its real clock, 15 ns. The input pins change 2 ns after the clock edge, and the output pins are compared with the Python model's 14 ns after it, at
every clock, so any output that has not settled one nanosecond before the next edge counts as a difference.

| Corner | Run | Clocks | Output changes | Differences from the model |
|---|---|---|---|---|
| slow (1.08 V, 125 C), where setup is tight | `ook.5` (an OOK transmitter: hardware-timed pin writes, serial unit) | 43,644 | 207 | **0** |
| typical (1.20 V, 25 C) | the same | 43,644 | 207 | **0** |
| fast (1.32 V, -40 C), where hold is tight | the same | 43,644 | 207 | **0** |

(The model's list for this run has 208 entries, one of them the initial all-zero level.) The raw results are in
[`gl_data/delay_sim/`](gl_data/delay_sim/).

**The delays are in effect, shown by a control that must fail.** With the outputs read 2.4 ns after the edge instead of 14 ns (the output buffer of the one change in the first 20,100
clocks settles 2.76 ns after the edge, slow corner), the run fails at exactly that clock, 20,026, and nowhere else (`gl_data/delay_sim/negative_control_slow_TS2.4.txt`). Without
the SDF the same bench sees the change at 0 ns.

Choosing when the inputs change matters, and it showed in a first control: with the inputs changing 0.3 ns after the edge instead of 2 ns, the chip's output moved one clock earlier
than in the zero-delay run, which fits the chip's clock tree reaching its flip-flops later than 0.3 ns after the pin edge, so that a pin that changes 0.3 ns after the edge is already
captured at that edge. The 2 ns of the table is after that; what the real board does is set by the Tiny Tapeout shell's pin timing, which this bench does not model.

## What it shows, and what it does not

- It shows that with the real cell and wire delays of the layout, at the 15 ns clock, in each of the three corners, one protocol run of 43,644 clocks produces the model's pins at every clock:
  nothing the program depends on is captured late or early. The clock tree's wire and buffer delays are in, and so is the SRAM
  macro's 5.1 ns (slow) clock-to-output delay.
- **Icarus does not check setup and hold times.** A violation shows up only if it changes a captured value in the simulation; the margin of the layout is the static timing analysis
  of the `gds` job (slow corner, setup slack +0.064 ns at 15 ns), and this run is the check that the logic survives the delays, not a replacement for it.
- The cell models are two-valued (flip-flops start at 0) as in the Verilator runs. On 26 December the older four-valued Icarus replays (`blind/gl_replay.sh`, zero delay) did not
  reproduce on this machine: the flip-flops without a reset start undefined and the undefined values reach the outputs from the first clock, for a netlist, cell files, test code and Icarus
  that are byte for byte the ones of the run of 25 December that passed. That is not explained. The two-valued runs (all 116 recorded runs and the 1.87 billion clock soak in
  Verilator, and this run in Icarus) agree with the model.
- One protocol and 43,644 clocks per corner, because Icarus runs about 50 clocks per second after eight minutes of reading the SDF. It is a sample of the delay behaviour,
  not coverage: the 84 million clocks of zero-delay replay are the volume, this is the check of the delays.
