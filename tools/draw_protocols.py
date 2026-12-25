#!/usr/bin/env python3
"""A public random draw of protocols to implement, so that the ones we show are not the ones we picked.

The pool is every protocol decoder in sigrok (libsigrokdecode 0.5.3, `ls $SIGROKDECODE_DIR`) except
  - decoders that are not protocols on a pin (CPU disassemblers, statistics, filters, helpers), and
  - the protocols already covered when the draw was made (listed in COVERED).
The draw is `random.Random(seed).sample(pool, n)` with the seed being a string that was fixed in advance.
Run it again to check: the same pool and seed give the same list.

    tools/draw_protocols.py --pool-file pool.txt          # one decoder id per line, from sigrok
    tools/draw_protocols.py --sigrok-dir /usr/share/libsigrokdecode/decoders
"""

import argparse
import os
import random

NOT_PROTOCOLS = {"arm_etmv3", "arm_itm", "arm_tpiu", "common", "counter", "guess_bitrate", "jitter", "timing", "signature",
                 "i2cdemux", "i2cfilter", "miller", "mcs48", "z80", "lpc", "ssi32", "graycode", "morse", "seven_segment",
                 "jtag_ejtag", "jtag_stm32", "edid", "hdcp", "cfp", "xfp", "usb_request", "usb_power_delivery"}
COVERED = {"uart", "spi", "i2c", "jtag", "swd", "mdio", "can", "lin", "onewire_link", "onewire_network", "midi", "modbus",
           "dmx512", "ir_nec", "ir_rc5", "rgb_led_ws281x", "rgb_led_spi", "usb_signalling", "usb_packet", "i2s", "wiegand",
           "ps2", "dali", "spiflash", "sdcard_spi", "max7219", "eeprom24xx", "ds1307", "lm75"}
# the first public draw (seed "jane-street-protocol-emulator-asic-2027-01-18"), all twelve implemented
BLIND_ONE = {"qi", "tdm_audio", "ir_rc6", "swim", "spdif", "enc28j60"}   # the six of the first blind test
BLIND_TWO = {"atsha204a", "ds28ea00", "mxc6225xu", "mrf24j40", "nrf24l01", "ook_oregon", "amulet_ascii", "dsi", "cc1101", "ac97", "ook",
             "maple_bus", "pca9571", "gpib", "ieee488", "rtc8564", "nes_gamepad", "ade77xx", "em4100", "t55xx"}   # the twenty of the second batch
# batches 3 and 4 (seventeen drawn from what was left; twelve first, then the five that remained)
BLIND_THREE = {"sda2506", "adns5020", "em4305", "x2444m", "sdcard_sd", "tca6408a", "rfm12", "am230x", "avr_pdi", "tlc5620", "ook_vis",
               "rc_encode", "adf435x", "aud", "avr_isp", "pan1321", "pwm"}
# batch 5 is not a draw: the pool was empty, so every decoder that the team's own NOT_PROTOCOLS list had set aside but that reads a pin or a
# bus (a CPU bus, a line code, a bus-attached register map, ARM trace) was run. NOT_PROTOCOLS above is left as it was so earlier draws repeat.
BLIND_FIVE = {"lpc", "usb_power_delivery", "miller", "morse", "graycode", "seven_segment", "cfp", "xfp", "edid", "hdcp", "jtag_ejtag",
              "jtag_stm32", "ssi32", "usb_request", "arm_tpiu", "arm_itm", "arm_etmv3", "z80", "mcs48"}
FIRST_DRAW = {"iec", "nunchuk", "ds2408", "parallel", "ds243x", "st7735", "dcf77", "flexray", "mlx90614", "cec", "eeprom93xx",
              "stepper_motor", "microwire"}


# the seed string of each draw, committed before that draw was run
SEEDS = {"first": "jane-street-protocol-emulator-asic-2027-01-18", "blind": "jane-street-protocol-emulator-blind-test-2027-01-18",
         "blind2": "jane-street-protocol-emulator-blind-batch2-2027-01-18", "blind3": "jane-street-protocol-emulator-blind-batch3-2027-01-18",
         "heldout": "jane-street-protocol-emulator-heldout-2027-01-18"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sigrok-dir")
    ap.add_argument("--pool-file")
    ap.add_argument("--seed", default=None, help="default: the seed that was committed for the chosen pool (see SEEDS)")
    ap.add_argument("-n", type=int, default=12)
    ap.add_argument("--heldout", action="store_true", help="the held-out round: every protocol decoder (nothing removed because it was done before), "
                    "given to agents that see no repository (blind/HELDOUT.md)")
    ap.add_argument("--blind3", action="store_true", help="the pool of the third blind batch: also without the twenty of the second")
    ap.add_argument("--blind2", action="store_true", help="the pool of the second blind batch: also without the six of the first blind test")
    ap.add_argument("--blind", action="store_true", help="the pool of the blind test: also without the first draw's twelve")
    a = ap.parse_args()
    if a.pool_file:
        ids = [l.strip() for l in open(a.pool_file) if l.strip()]
    else:
        ids = sorted(d for d in os.listdir(a.sigrok_dir) if os.path.isdir(os.path.join(a.sigrok_dir, d)))
    if a.heldout:
        pool = sorted(set(ids) - NOT_PROTOCOLS)
        seed = a.seed or SEEDS["heldout"]
        print(f"{len(ids)} decoders, {len(pool)} in the pool, seed {seed!r}")
        for i, d in enumerate(random.Random(seed).sample(pool, a.n), 1):
            print(f"{i:2}  {d}")
        return
    later = a.blind2 or a.blind3
    pool = sorted(set(ids) - NOT_PROTOCOLS - COVERED - (FIRST_DRAW if (a.blind or later) else set()) - (BLIND_ONE if later else set())
                  - (BLIND_TWO if a.blind3 else set()))
    seed = a.seed or SEEDS["blind3" if a.blind3 else "blind2" if a.blind2 else "blind" if a.blind else "first"]
    print(f"{len(ids)} decoders, {len(pool)} in the pool, seed {seed!r}")
    for i, d in enumerate(random.Random(seed).sample(pool, a.n), 1):
        print(f"{i:2}  {d}")


if __name__ == "__main__":
    main()
