# Brief for a blind-test agent

You are taking part in a blind test of a programmable protocol-emulator chip called Pinwheel (a 4-thread barrel processor whose pin I/O
is timed by hardware). A protocol was drawn at random and given to you. Your job: write firmware (or host-side sequences on top of an
existing generic program) so the chip speaks that protocol on its pins, and prove it with sigrok, an independent decoder.

## Where things are (working directory /srv/asic-comp, a git repo)

Read first: blind/README.md, blind/RESULTS.md (six earlier blind tests with their lessons), blind/harness.py (the bench API),
blind/example_uart.py, docs/isa.md, docs/info.md, the header of tools/pwasm.py (assembler syntax and `--check`), and a few programs in
programs/ for style. Generic programs exist that you may reuse unchanged (say so if you do): spi_host.pws, i2c_master.pws,
onewire_master.pws, sync2wire.pws, uart_cfg.pws, uart_tx.pws, stream_tx.pws (plays a bit stream built by the host from data memory),
capture.pws / replay.pws, i2s_tx.pws. Examples: blind/enc28j60/check.py (host driver over a generic program with a device model),
blind/qi, blind/ir_rc6, blind/spdif (new firmware), test/test_devices.py (several device models: I2C devices via test_apps.I2CDevice, a
1-Wire device OneWireDevice, a SPI device SpiDevice in test_apps.py). The model tools/pwsim.py is cycle-exact to the RTL.

Decoder sources: /tmp/sigrok/root/usr/share/libsigrokdecode/decoders/<id>/pd.py (read it as an engineer reads a spec; also use your own
knowledge of the protocol). Run python with `SIGROK_PREFIX=/tmp/sigrok/root`. If sigrok's decoder itself crashes, do what
blind/swim/check.py does (a private patched copy, asserting the original text first) and say so.

## Hard rules

- Do NOT modify the RTL (src/), the assembler, the model, existing programs, tests or docs, and do not run git commands that change
  history or push. Write only inside blind/<protocol id>/ (create it). You may read anything.
- The hardware is fixed. If the chip cannot do something (speed, pins, memory, instructions), say so plainly and do the best honest
  thing. Do not fake a result.
- The check must be meaningful: the payload must reach the pins through the firmware / mailbox / data memory, and check.py must assert
  that sigrok decodes exactly it. Use at least two different payloads or operations in one run. Expected values are computed in
  check.py, never in the firmware. If a responding device is needed, write a small Python device model in check.py (a callback
  device(bench, cycle) passed to Bench.run, or a hook on b.chip.hooks if the clock also advances during host frames).
- Stop when it works or after about 60 tool calls. Report honestly either way, including "does not work" with reasons.

## Deliverables in blind/<protocol id>/

- firmware.pws, if you wrote new firmware (otherwise say which existing program you reuse),
- check.py, runnable as `cd /srv/asic-comp/blind/<id> && SIGROK_PREFIX=/tmp/sigrok/root python3 check.py`, printing PASS or failing
  with an assertion,
- NOTES.md: tool calls used, attempts, what was hard, hardware limits hit, program size in words, whether
  `python3 tools/pwasm.py ... --check --tick N` certifies the timing, and an honest verdict: works / works with limits / does not work.

Finish with a short report of the same verdict.
