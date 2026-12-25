# Instruction-set proof: the core against a specification written from the manual

`formal/isa_spec.v` is a small combinational module that says what each of the 32 instructions does. It was written from
[isa.md](isa.md), not from `src/pw_core.v`, and shares no text with it. `formal/isa_props.vh` instantiates it next to the core
and asks a solver to prove, for **every** instruction word and **every** state of the surrounding registers, that the core does
what the specification says. A mistake on either side (the core, or my reading of the manual) shows up as a failed assertion.

```
formal/isa.sh            # proves it, writes formal/isa.log (about 15 seconds, plain Yosys)
formal/isa_mutants.sh    # 38 deliberately wrong versions of the core; each must make the proof fail
```

## What is proved

1. **The execute stage.** For any instruction word in stage 2, any operands, flag, PC, link register, tick flag, input pins
   and system-register value, the core's decisions agree with the specification on: whether a register is written and with what;
   whether the flag is set and to what; whether the link register is set; halt; whether a system register is written (and that the
   value written is the named register); whether the tick, the host mailbox word or the received word is consumed; and the PC of the
   next instruction. This covers all 32 opcodes with all operand and immediate values at once, not a sample.
2. **Operands and decode.** The operands the stage reads are the registers of the thread that owns the instruction, named by the
   instruction's own register fields. No other thread can have written them between the read and the use.
3. **Commit.** What stage 2 decides reaches stage 3 unchanged, and the commit changes the thread's state exactly so: the PC becomes the
   next PC, the flag takes the new value only for a test, the link register becomes PC+1 only for `call`, the register file takes the
   result in the named register of that thread, `halt` clears the thread's run bit. A clock with nothing valid at the commit stage
   changes none of PC, flag, link register. The address fetched next for a thread is the PC the thread now has.
4. **The system registers that are plain storage.** `csrr` of each of the registers 0 to 22, 25, 27 and 28 returns the field the manual
   names, of the thread that executes it, and the CRC state and data memory answer in stage 2 as the manual says.
5. **Writing those registers.** A `csrw` that commits to STEPL, STEPH, INIT, TCFG, MBXO, POUT, POE, TOUT, TOE, TXD, TXN, TXCFG, RXCFG, CRCPL,
   CRCPH, CRCN or SCFG leaves the thread's register holding the value in the width the manual gives, and the other half of a register
   that is split in two unchanged; writing TCFG clears the tick-pending flag and writing MBXO marks the mailbox full. With part 4, a value
   written reads back. Clocks with a host command are left out, because host commands also write some of these registers.

The proof is by k-induction (the `sat -tempinduct` pass of Yosys) on a copy of the core with 16-word memories, the same copy as
[formal.md](formal.md) describes, with the same three textual changes. It closes at induction length 2. It was run with Yosys 0.33, 0.55
and 0.72 and gave the same result.

## What it checks the proof against: 38 wrong cores

`formal/isa_mutants.sh` replaces one exact piece of text of the core's copy (the chip sources are untouched) and requires the proof
to fail. The 38 variants are listed in the script; they are wrong operand order of `sub`, the wrong half of `ldh`, `andi` keeping the
upper byte, shift amounts, `tltu` as `<=`, `tbit` with a 3-bit index, `bt` inverted, `djnz` comparing the wrong way, `call` not
jumping, `wpin` inverted, `sync` not waiting, the link register set to PC+2, `ret` not jumping, `addi` not sign-extending, `teqi` on the
low byte only, reading the wrong register or the wrong source register, `halt` not stopping the thread, `TID` wrong, `POE` reading
`POUT`, `tz` on the low byte, `xor` as `or`, the fetch address off by one, `csrw` taking the wrong register, `ldi` shifted, `mov` taking the
wrong operand, the flag, the PC or the register file not written, a register written into the wrong thread, the CRC state words swapped, and seven wrong writes of system registers (`STEPH` keeping the wrong bits, `TCFG` losing bit 7, `MBXO` not marked full, `POUT` not updated, `TXN` and `SCFG` too narrow, `CRCPH` overwriting the low half). A variant whose replacement text is not found exactly once is reported `BAD SITE`, not counted as caught.
The log is `formal/isa_mutants.log`.

## What it does not show

- **It is not independent of the people.** The specification is independent of the RTL text, but the same author read the same manual.
  A sentence in the manual that I misread the same way twice would not be found. Where the manual is silent the proof says nothing.
- **System-register writes** are covered for the registers listed in part 5 (storage with at most the tick-pending side effect); the effect of the others (`TSTAT`, `SUS`, `CRCIN`, `DATA`, and what the bit clock, serial unit and pins then do)
  is not. What each system register then does (the bit clock, the serial unit, the CRC unit, the pins) is checked by the other formal
  properties, the cycle-accurate model comparison in `test/test_model_match.py`, and the RTL tests, not here.
- **The program memory contents** (that the word fetched is the word in memory at that address) are not part of this proof; the fetch
  address is. The host link, reset and hardware timing are in [formal.md](formal.md).
- **Host commands** that set a PC or reset a thread in the very clock of a commit are excluded from the commit property (they override it by design).
- It runs on the RTL (a 16-word-memory copy), and the gate-level netlist is tied to that RTL by the separate equivalence check
  ([equivalence.md](equivalence.md)).
