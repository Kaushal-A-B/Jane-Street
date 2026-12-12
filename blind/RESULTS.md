# Blind test results

Six protocols were drawn at random (`README.md`, commit `ec4afda`, drawn before any agent started). Each went to a separate agent with
a fresh context. All six produced firmware that sigrok decodes exactly as sent. The firmware was then replayed on the RTL.

| Drawn | Result | Size | Timing proven by `pwasm --check` | Real limits found |
|---|---|---|---|---|
| qi | works | 116 words | yes, down to a 128-clock tick (real tick 15000) | none; the coil modulation is analogue and out of scope |
| tdm_audio | works, with a speed limit | 86 words | yes, 24-clock tick | BCLK has to come from software: about 1.2 MHz, so a 6 MHz TDM link is out of reach |
| ir_rc6 | works | 96 words | yes, down to a 36-clock tick | the 36 kHz carrier is not generated (neither in our rc5 and nec firmware) |
| swim | works, with limits | 159 of 160 words | **no**: the receive path waits for the target with the clock running | program memory is full; no timeout on the receive path; timing of the entry sequence follows the decoder, not a real STM8 |
| spdif | works, with limits | 141 words | yes, 24-clock tick | 19.5 kHz frame rate at 60 MHz (not an audio standard rate); the host link is the next wall; channel-status block not generated |
| enc28j60 | works, with limits | the existing `spi_host.pws`, 130 words | (the existing program) | the chip does not run the sequence by itself: every byte is one mailbox word from the host, so bytes inside a frame are 1000 or more clocks apart |

Each check (`blind/<name>/check.py`) sends several different payloads through the mailbox or data memory and asserts that sigrok decodes
exactly them; the expected values are computed in the check, not in the firmware. Several agents also showed that the check can fail
(deliberate mutations of the firmware or of the expected values). I re-ran every check myself.

## Replayed on the RTL

The agents used the Python model, which matches the RTL pin for pin on the test programs. To check the firmware on the RTL itself,
`blind/harness.py` records the host frames and every input-pin change of a run (`BLIND_DUMP=prefix`), and
`test/test_blind_replay.py` plays them into the RTL simulation and requires the output pins to equal the model's at every clock.
A control run with the last frames removed fails, as it must.

| Run | Clocks compared | Output changes | Result |
|---|---|---|---|
| ir_rc6 | 248,300 | 265 | identical |
| qi | 460,220 | 1,548 | identical |
| tdm_audio, 4 slots | 77,800 | 1,035 | identical |
| tdm_audio, 8 slots | 97,000 | 1,547 | identical |
| spdif | 665,583 | 13,610 | identical |
| swim | 682,700 | 666 | identical |
| enc28j60 | 2,039,780 | 5,441 | identical |

This shows that the RTL does what the model does with this firmware. It does not decode the RTL's pins with sigrok again (the pins
are identical, so the decode is too).

## What sigrok's own decoders got wrong

Independent decoders have bugs too, and the agents found some while working:

- **swim:** the packaged decoder raises an error on any input (it reads the sample rate in `start()` before it exists). The check runs it
  from a private copy of the decoder with that one initialisation moved, and asserts the original text first. The decoding logic is untouched.
- **qi:** the decoder crashes on header 0x81 (it formats a list with `%`), so the check uses 0x85, which has the same length.
- **tdm_audio:** the decoder never uses its `channels` option and numbers slots from 1.
- **spdif:** the decoder measures its first pulse from sample 0, so the capture starts at the first edge, and it drops the first subframes
  while it recovers the clock.

## What this test is and is not

- It is a test of whether the chip can be programmed for protocols the designers did not choose, by people who did not design it.
  Six of six worked at the pins, with limits that are stated above.
- The agents are language models of the same family as the assistant that helped write the project, not human strangers. They were given
  our documents, the assembler, the model and our programs as examples, and could read the decoder source. That is not zero help, and a real
  third party would need longer.
- Everything ran on the model first. Speeds were scaled in several checks (the model runs faster than real time); where an agent also ran at the
  real rate it says so in its notes (`ir_rc6`, `qi`).
- A protocol working "at the pins" is not the same as working in a real system: none of these has met a real device.
