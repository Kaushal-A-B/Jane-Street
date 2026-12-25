# Held-out round: protocols given to agents that never saw the repository

The earlier blind rounds (`README.md`, `RESULTS.md`) drew protocols at random, but the agents worked in the repository and could read the
RTL, the tests and our own firmware. This round removes that. Each protocol was given to a separate agent in a directory that holds only what
a person outside the project would have: the instruction-set manual, the assembler, the Python cycle model of the chip, a bench with sigrok
decoding, generic example programs, and the sigrok source of the decoder for the protocol it was given. Nothing of the RTL, the tests, the
other blind results or our firmware for that protocol (or for its generic engine, where one exists) is in it.

## The draw

`tools/draw_protocols.py --heldout -n 8`, seed string `jane-street-protocol-emulator-heldout-2027-01-18` (written into the script before the
draw, which was run once; nothing was dropped or re-drawn). The pool is every sigrok protocol decoder except the 27 that read no pin or bus
(`NOT_PROTOCOLS`): 85 decoders, **including those already done** by hand or blind, because the question here is whether an outsider can do
them from the documentation, not whether they can be done.

| # | Drawn | What it is | Agent's verdict | New firmware |
|---|---|---|---|---|
| 1 | spiflash | SPI flash commands (stacked on `spi`) | works | 48 words |
| 2 | stepper_motor | step and direction pulses, speed and position | works | 43 words |
| 3 | mrf24j40 | Microchip 802.15.4 radio over SPI | works with limits | 48 words |
| 4 | lm75 | I2C temperature sensor | works with limits | none: unchanged `i2c_master.pws` |
| 5 | gpib | IEEE-488 bus with the three-wire handshake | works with limits | 58 words |
| 6 | ds243x | 1-Wire EEPROMs DS2431/DS2433 | works with limits | none: unchanged `onewire_master.pws` |
| 7 | ir_rc5 | Philips RC-5 infrared | works with limits | 54 words |
| 8 | t55xx | T55xx RFID tag, reader-to-tag writes | works | 50 words |

## What was done with each result (by the maintainers, not the agent)

1. **The agents' files were kept unchanged** (`heldout/<protocol>/work/`, sha256 of each in `heldout/AGENT_FILES.sha256`; each folder has symlinks that
   reproduce the layout of the agent's directory, so `check.py` runs as written).
2. **Each `check.py` was re-run from the repository**: all eight print PASS.
3. **The tool-call logs were audited.** Every Bash, Read, Glob and Grep call of every agent was searched for any path other than its own directory,
   `/tmp/sigrok` and scratch files: none read or listed the repository (the only other paths were throw-away `/tmp/x.hex`-style assembler outputs).
   Isolation is by instruction and by audit after the fact; the agents could in principle have read the repository, and did not.
4. **The static timing certifier** (`pwasm.py --check --tick N`) was run on the six new firmwares: **all six are certified** (late flag and timed writes
   proven). The agents could not run it: the sandbox builder left `pwcheck.py` out, which every agent reported (a fault of ours, fixed in
   `make_heldout_sandbox.sh` after the round; the round itself was not repeated). Their only timing evidence was the model's late flag, plus
   sweeps of the tick (spiflash fails below 52 clocks per tick, mrf24j40 fails at 32 clocks per half period and below).
5. **Every run was replayed on the RTL** (`blind/replay_heldout.sh`): the host frames and input pin changes of each model run are played into the
   RTL simulation and the output pins must equal the model's at every clock.

| Protocol | RTL replay (clocks, output changes) | Certified at |
|---|---|---|
| gpib | agrees at all 95,696, 225 | tick 128 |
| ir_rc5 | agrees at all 72,300, 360 | tick 64 |
| lm75 | agrees at all 288,700, 335 | (unchanged `i2c_master.pws`) |
| stepper_motor | agrees at all 198,200, 58 | tick 64 |
| spiflash | agrees at all 478,316, 1,718 | tick 64 |
| mrf24j40 | agrees at all 310,404, 1,545 | tick 48 |
| ds243x | agrees at all 1,460,700, 1,645 | (unchanged `onewire_master.pws`) |
| t55xx | agrees at all 6,183,200, 15,567 | tick 240 (assumption 5 of the certifier applies: the firmware reads data memory while the clock runs) |

## What the agents found (their words condensed; details in each `work/NOTES.md`)

- **Decoder behaviour that is not the chip's:** the `lm75` decoder never updates its register pointer (pointer, config and limit writes decode wrongly, a negative
  temperature decodes as 231); the `gpib` decoder emits an item only when the next DAV edge arrives, so the last byte of a capture is never annotated, and its
  `sample_total` option loops forever in this build; `ds243x` expects the DS2432's 8-byte write and 20-byte MAC for both families; `t55xx` works on carrier edges, so the
  firmware had to generate the 125 kHz field itself.
- **Chip limits met:** the generic `spi_master.pws` raises chip select after every byte, so both SPI flash and the radio needed new firmware that holds it; SPI clocks of
  about 470 to 625 kHz at the 60 MHz-equivalent rate; GPIB is push-pull on the chip and a real bus needs open-collector drivers; no timeout if no listener answers.
- **Scaled timing:** the checks run faster or slower than the real protocol where needed (the RC-5 bit is 128 clocks, not 53,000; the 1-Wire reset is exactly the
  decoder's 480 us minimum and fails if the tick does not divide 2^24).

## What this shows and what it does not

It shows that eight protocols drawn from a public list (five of which we had already done by hand, with our firmware or tests withheld from the agent; the other three are earlier blind-round protocols, whose results the agents did not see) were programmed by someone with
only the manual, the assembler and the model, in 11 to 27 tool calls each, that sigrok decodes the result, that the static timing proof holds for the new
programs, and that the RTL does what the model did.

It does not show: that outside engineers can do it (the agents are language models of the same family that helped build the project, and the model they were given
was written by the same people as the manual); that the manual is complete (the agents had the Python model, which resolves any doubt about the chip's behaviour
and is not an independent source); that the sandbox was unreachable (an audit of tool calls, not a barrier); or anything about silicon, which this project has not got.
The seed was ours, not a public random beacon, and was fixed before the draw.
