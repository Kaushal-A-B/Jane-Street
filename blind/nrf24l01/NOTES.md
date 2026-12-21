# nRF24L01(+) on Pinwheel: notes

Verdict: **works with limits**. The chip speaks the nRF24L01(+) SPI command set and sigrok's `spi` + `nrf24l01` decoders decode
every byte as sent. The limit is that the command sequencing lives on the host (one mailbox word per SPI byte) and the radio itself is
only a Python model.

## What was done
- Firmware: `programs/spi_host.pws` reused **unchanged** (no `firmware.pws`). Mode 0, 8 bits, SCK = P1, MOSI = P2, CSN = P3,
  MISO = input P1, CE = P4 (the firmware's D/C output, mailbox command 4). IRQ is not wired. Size: **130 words** of 160 (assembled
  with `MISOPIN=1`).
- `check.py` holds the nRF24 command layer on the host: R_REGISTER, W_REGISTER (1 and 5 byte registers, LSByte first), ACTIVATE 0x73,
  W_TX_PAYLOAD (also 32 bytes of binary data), W_TX_PAYLOAD_NOACK, W_ACK_PAYLOAD, R_RX_PAYLOAD, R_RX_PL_WID, FLUSH_TX/RX,
  REUSE_TX_PL, NOP, STATUS write-1-to-clear, CE pulses.
- `check.py` also holds a device model: register file with reset values, STATUS (RX_DR, TX_DS, RX_P_NO, TX_FULL), FIFO_STATUS, 3-level TX
  and RX FIFOs, transmit started by CE high in PTX mode (TX_DS after 1500 clocks), a packet injected into the RX FIFO when PRX and CE are
  high. It drives MISO so reads return real data (it runs as a chip hook so it sees every clock).
- Scenario: NOP + reset-value reads (CONFIG, EN_AA, RF_SETUP, RX_ADDR_P0, FIFO_STATUS); configure PTX (SETUP_AW, SETUP_RETR, RF_CH=76,
  RF_SETUP, 5-byte TX_ADDR and RX_ADDR_P0, EN_AA, EN_RXADDR, RX_PW_P0, ACTIVATE, FEATURE, DYNPD, CONFIG) and read back; send
  "Hello nRF24!" (CE pulse, poll TX_DS, clear); send a 32 byte binary payload with NOACK; W_ACK_PAYLOAD pipe 3; REUSE_TX_PL; switch to
  PRX; a 9-byte packet arrives; poll RX_DR, R_RX_PL_WID, R_RX_PAYLOAD, clear RX_DR.
- Checks: (1) values the host read back through the pins equal what was written / what the model holds; (2) the model's "on air" packets
  equal the payloads (and TX_ADDR, RF_CH at that moment); (3) sigrok `spi:...,nrf24l01` yields exactly the expected list of 111
  annotations (command names, `Reg STATUS` on every transaction, `Cmd W_REGISTER: NAME = "hex"` MSByte first for 5-byte registers,
  `TX payload`/`RX payload`/`ACK payload for pipe N` with the decoder's escaping, `Payload width`, `Cmd ACTIVATE`), with no warnings
  (unknown command, excess byte, missing data bytes). Expected annotations are computed from the host's operations, never from firmware or decoder.
  (4) no late flag. A mutation (one expected payload letter changed) makes the check fail at the right annotation.

## Effort
- About 14 tool calls. check.py ran 4 times: first run already matched the full annotation list; the only failure was my own hard-coded
  string (0xFE and 0xFF are printable Latin-1 to the decoder, so they appear as þ and ÿ, not `\xFE`).
- No sigrok decoder crash; no patched decoder copy needed.

## Hardware limits / honest points
- The chip does not run an nRF24 sequence by itself: CS low, each byte, CS high are separate mailbox commands, so bytes inside a frame are
  1000 or more clocks apart (CSN stays low; the nRF24 has no inter-byte timeout, the decoder does not care).
- SCK rate: the smallest half period the static certifier proves is 58 clocks (SCK about 517 kHz at 60 MHz); the check runs at 80 (375 kHz)
  by default, and also passes with `HALF=58`. The nRF24 allows up to 10 MHz, so this is slow but within its limits. 10 MHz is out of reach
  for this firmware (a 6-clock half period).
- The radio part (2.4 GHz, packet air format, auto-ack, retransmission, MAX_RT, IRQ pin) is not generated; the model fakes TX_DS/RX_DR.
  The IRQ pin is not driven or read. Power-up 1.5 ms / 130 us settling times are not modelled.
- Only the Python model was run; no RTL replay was done by me.

## Timing certification
`python3 tools/pwasm.py programs/spi_host.pws -D STEP_LO=.. -D STEP_HI=.. -D MISOPIN=1 --check --tick N`:
CERTIFIED (late flag PROVEN, timed writes PROVEN) for ticks 58, 60, 64, 70, 80 (STEP from `pwsim.step_defs(N)`); REJECTED at 57 and below.
Informational: two mailbox-out-overwrite hazards are unproven (the host must read each reply before the next command; the check does).
