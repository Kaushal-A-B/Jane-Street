# Is the chip that was routed the chip that was designed?

The Tiny Tapeout flow turns the RTL into a gate-level netlist, places and routes it, inserts clock buffers, hold fixes and
antenna diodes. The gate-level simulation in CI runs a subset of the tests on that netlist. This proof covers all of it:
for every value of every input, the routed netlist computes the same function as the RTL.

`formal/netlist_equiv.sh` does it, and CI runs it after every GDS build (job `equiv` in `.github/workflows/gds.yaml`, about
four minutes):

1. **Both sides to bit-level gates.** The RTL is read by Yosys (`proc`, `flatten`, `memory_map`, `techmap`; the SRAM stays a black box
   as in the flow). The routed netlist `tt_submission/tt_um_protocol_emulator.v` is read with the cell functions taken from the PDK's own
   Liberty file for the exact PDK version of the build.
2. **Registers matched one to one by name.** 5,079 flip-flops and latches of the routed netlist are matched to 5,079 registers of
   the RTL by a net name they share (`formal/netlist_cut.py`). A netlist register with no RTL partner would fail the run. For every
   matched pair the clock edge (traced through the clock tree back to `clk`) and the kind (flop or latch, enable polarity) must agree.
3. **Cut at the registers.** Every register and the SRAM macro are cut out: the register's output becomes an input and its data,
   enable and reset become outputs, with the same names on both sides; the macro's output pins are inputs and its input pins are outputs.
4. **SAT.** A miter of the two cut designs is handed to a SAT solver: no input assignment makes any output differ. Values the RTL
   leaves undefined (`x`) are taken as don't care.

Since every register has the same input and the same next-state function on both sides and the same clock, the two designs are
the same state machine. The result is in the log of the CI job: "EQUIVALENT".

**The proof can fail.** The script has a mode that changes one gate of the netlist (a NAND2 becomes a NOR2) and requires the proof to
fail; CI runs it. (An early version of this proof passed that test wrongly, because an optimisation step in Yosys treats `x` as
anything: the first version proved everything, including a deliberately broken netlist. The ABC step was removed and the test was added.)

## What it does not cover

- **Four registers of the RTL do not exist in the netlist.** `core.rxc[g][4]`, the top bit of each thread's receive bit counter,
  counts 0 to 15 and wraps, so it is 0 forever and synthesis removed it. The proof replaces them with 0 and requires their next-state
  logic to be 0 for every input: the inductive step that justifies the removal (the reset value is 0).
- **Timing.** The proof says the function is the same, not that it is fast enough. Timing is closed by the flow's static timing analysis
  (setup +0.11 ns in the slowest corner).
- **Power, the physical layout, DRC.** The flow's own checks (LVS, antenna, precheck) cover those.
- **The SRAM macro itself.** Its pins are compared, its inside is the PDK's.
- **Equivalence of states that the flow could not reach in either design.** Unreachable states are compared too (a stricter test than needed).
