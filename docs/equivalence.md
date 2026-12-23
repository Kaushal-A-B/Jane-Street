# Is the chip that was routed the chip that was designed?

The Tiny Tapeout flow turns the RTL into a gate-level netlist, places and routes it, inserts clock buffers, hold fixes and
antenna diodes. The gate-level simulation in CI runs a subset of the tests on that netlist. This proof covers all of the logic:
for every value of every input and every register, the routed netlist computes the same next state and the same outputs as the RTL,
under the exceptions listed below.

`formal/netlist_equiv.sh` does it, and CI runs it after every GDS build (job `equiv` in `.github/workflows/gds.yaml`). The proof
itself is a SAT run of several minutes (7 to 12 minutes of wall time measured on a shared, niced single core, Yosys 0.55 and 0.72).

1. **Both sides to bit-level gates.** The RTL is read by Yosys (`proc`, `flatten`, `memory_map`, `techmap`, `dffunmap`; the SRAM stays
   a black box as in the flow). The routed netlist `tt_submission/tt_um_protocol_emulator.v` is read with the cell functions taken from the
   PDK's own Liberty file (typical corner; the corner does not change a cell's function) for the exact PDK version of the build.
2. **Registers matched one to one by name** (`formal/netlist_cut.py`). 5,079 flip-flops and latches of the routed netlist (2,519 flops,
   2,560 latches) are matched to 5,079 registers of the RTL by a net name they share. The run **fails** if
   - a netlist register has no RTL partner (the allowlist `ALLOW_GATE_ONLY` is empty; on the CI netlist none is unmatched: clock-tree
     buffers, hold-fix delay cells, antenna diodes, tie cells and fill are not registers);
   - an RTL register has no netlist partner, except the four of the next paragraph;
   - for a matched pair any of these differ: flop or latch; the clock edge (traced through the clock tree back to `clk`);
     the kind of reset (none, or asynchronous; a synchronous reset is logic in front of D and is covered by step 4); the **value** a reset
     sets (0 or 1: 512 registers have an asynchronous reset, all to 0 in both designs); the enable structure.
   The polarity of a reset or enable pin is not compared as such, only the level at which it acts: the script cuts out
   "reset pin is active" and "latch is transparent", so the same circuit with an inverter on the other side counts as equal (this
   matters: Yosys 0.72 writes the reset of the netlist flops active high, 0.55 active low, and an earlier version of this script
   failed or passed depending on the Yosys version).
3. **Cut at the registers.** Every register and the SRAM macro are cut out: the register's output becomes an input, and its data (D),
   its reset-is-active and its latch-is-transparent signals become outputs, with the same names on both sides.
4. **SAT.** A miter of the two cut designs is handed to a SAT solver: no input assignment makes any output differ. This covers the
   next-state logic of every register (including a synchronous reset and its value, which are part of D), the asserted level of every
   asynchronous reset and latch enable, the primary outputs, and the pins of the SRAM macro. Values the RTL leaves undefined (`x`)
   are taken as don't care (see below).

Since every register has the same input and the same next-state function on both sides, the same clock edge, the same asynchronous reset
and the same reset value, the two designs are the same state machine. The result is in the log of the CI job: "EQUIVALENT".

## The planted faults: the proof can fail

`formal/netlist_equiv.sh NETLIST LIB plant:all` puts one fault at a time into a copy of the netlist and requires the check to fail.
CI runs it. (An early version of this proof passed that test wrongly, because an optimisation step in Yosys treats `x` as anything: the
first version proved everything, including a deliberately broken netlist. The ABC step was removed and the test was added.)

| mode | fault | caught by |
|---|---|---|
| `nand2` | a NAND2 in the middle of the netlist becomes a NOR2 | SAT |
| `dlogic` | the D input of one flop is inverted | SAT |
| `resetval` | one flop resets to 1 instead of 0 (PDK set/reset flop) | register comparison (reset value) |
| `resetkind` | one flop loses its asynchronous reset | register comparison (reset kind) |
| `enpol` | one latch is transparent when its enable is low instead of high | SAT (the asserted level of the latch enable) |
| `sram` | the two top address pins of the SRAM macro are swapped | SAT |

Before the register comparison was added, the unmodified script said EQUIVALENT for the `resetval` fault (checked on the CI netlist
with the same Yosys version).

## What it does not cover

- **Four registers of the RTL do not exist in the netlist.** `core.rxc[g][4]`, the top bit of each thread's receive bit counter,
  counts 0 to 15 and wraps, so it is 0 forever and synthesis removed it. The proof replaces them with 0 and requires their next-state
  logic to be 0 for every input *when the register itself is 0*: the inductive step. That the register is 0 after reset is not proved by
  the script (its reset is a synchronous reset in the RTL); it is read from the RTL. These four are the only registers that may be missing
  from the netlist: any other unmatched register of the RTL fails the run. (Earlier, every unmatched RTL register was silently tied to
  0 and every unmatched netlist register was left free; neither is possible now.)
- **Undefined values (`x`) of the RTL are don't care** (`miter -ignore_gold_x`). In the RTL, 4,495 inputs of multiplexers are the
  constant `x` after synthesis (4,128 on the first and 367 on the second data input; they come from array reads whose index can
  exceed the array and from `default` or uncovered branches that leave a value undefined). Where the RTL value is `x` the netlist may take either value, so a difference that only shows when such an index or case
  occurs is not found. Nothing is ignored on the netlist side (it has no `x`), so the proof says: for every input and state in which the RTL
  defines the value, the netlist gives that value. The script prints the count of these bits on every run.
- **The SRAM macro is a black box, cut at its pins.** Compared: the 90 input pin bits of the macro (clock, enables, address, data in, byte
  mask, delay, and the BIST pins) are outputs of the cut and must be the same function of the registers and inputs on both sides; each pin is
  compared by name and index, so two swapped pins are caught. The 16 data-out bits (`A_DOUT`) are the one shared free input of both
  sides: the logic that reads them is proved equal for every value they can take. Not compared: what is inside the macro (its content,
  its read and write behaviour, its timing, the BIST), and whether the macro as placed is the one named in the RTL; the connection of its
  power pins. The PDK and its DRC/LVS checks own those, and the gate-level simulation in CI covers its behaviour with a behavioural model.
- **Initial state.** Flops and latches are compared by what they do from any state, not by their power-up value: there is none in
  silicon.
- **Timing.** The proof says the function is the same, not that it is fast enough. Timing is closed by the flow's static timing analysis
  (setup +0.11 ns in the slowest corner).
- **Power, the physical layout, DRC.** The flow's own checks (LVS, antenna, precheck) cover those.
- **Matching by name.** A register is matched to its partner by a net name they share. A wrong match cannot pass: it would make the
  D logic differ. A netlist that matched every register but had *extra* logic that reaches nothing would still pass (it is unobservable).
- **Equivalence of states that the flow could not reach in either design.** Unreachable states are compared too (a stricter test than needed).
