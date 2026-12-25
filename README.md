![](../../workflows/gds/badge.svg) ![](../../workflows/docs/badge.svg) ![](../../workflows/test/badge.svg)

# Rotor: protocol emulator ASIC

A four-thread barrel processor whose pin I/O is timed by hardware. Software picks
what a pin does, the per-thread bit clock picks when. UART, SPI and I2C run as
firmware, all at once, one per thread.

- [Datasheet](docs/info.md)
- [Instruction set](docs/isa.md)
- `src/` RTL, `test/` cocotb tests (`cd test && make`)
- `formal/` SymbiYosys proofs of thread isolation and pin timing (`formal/run.sh prove`), and a proof of the instruction set against a specification written from the manual ([docs/isa-proof.md](docs/isa-proof.md), `formal/isa.sh`)
- `tools/pwasm.py` assembler, `programs/` thirty-five pieces of firmware
- [Checked by sigrok's decoders](docs/decoders.md): forty-one protocols and devices read back correctly by an independent implementation; with the blind test, a test for every protocol decoder sigrok has (104 of 112, [accounting](docs/sigrok_accounting.md), with the caveats there)
- `docs/gatelevel-replay.md`: 34 blind protocols run on the gate-level netlist, agreeing with the model at every clock
- `heldout/`: eight protocols programmed by agents that saw no repository ([blind/HELDOUT.md](blind/HELDOUT.md)); `test/test_real.py`: public recordings of real devices played into the chip ([docs/real-recordings.md](docs/real-recordings.md))
- `tools/verify_all.sh` re-runs the checks from a fresh clone and prints a table (`--full` for everything that runs without the gate-level flow)
- `tools/pwcheck.py` static timing certifier for firmware, `pwasm.py --check` ([how it works](docs/timing-check.md))

## Project site

`docs/site/` is a static project site (plain HTML, CSS and JavaScript, no build step): an overview with the
architecture and a gallery of the protocols and their waveforms, an assembly playground that runs
`tools/pwasm.py` unmodified in the browser (Pyodide), and a pin waveform viewer. The intended address is
https://kaushal-a-b.github.io/Rotor/. To look at it locally:

```
cd docs/site && python3 -m http.server 8000     # then open http://localhost:8000/
```

The site folder holds its own copies of `programs/*.pws`, `docs/waves/*.svg` and `tools/pwasm.py`;
`docs/site/sync.sh` refreshes them.

# Tiny Tapeout Verilog Project Template

## What is Tiny Tapeout?

Tiny Tapeout is an educational project that aims to make it easier and cheaper than ever to get your digital and analog designs manufactured on a real chip.

To learn more and get started, visit https://tinytapeout.com.

## Set up your Verilog project

1. Add your Verilog files to the `src` folder.
2. Edit the [info.yaml](info.yaml) and update information about your project, paying special attention to the `source_files` and `top_module` properties. If you are upgrading an existing Tiny Tapeout project, check out our [online info.yaml migration tool](https://tinytapeout.github.io/tt-yaml-upgrade-tool/).
3. Edit [docs/info.md](docs/info.md) and add a description of your project.
4. Adapt the testbench to your design. See [test/README.md](test/README.md) for more information.

The GitHub action will automatically build the ASIC files using [LibreLane](https://www.zerotoasiccourse.com/terminology/librelane/).

## Enable GitHub actions to build the results page

- [Enabling GitHub Pages](https://tinytapeout.com/faq/#my-github-action-is-failing-on-the-pages-part)

## Resources

- [FAQ](https://tinytapeout.com/faq/)
- [Digital design lessons](https://tinytapeout.com/digital_design/)
- [Learn how semiconductors work](https://tinytapeout.com/siliwiz/)
- [Join the community](https://tinytapeout.com/discord)
- [Build your design locally](https://www.tinytapeout.com/guides/local-hardening/)

## What next?

- [Submit your design to the next shuttle](https://app.tinytapeout.com/).
- Edit [this README](README.md) and explain your design, how it works, and how to test it.
- Share your project on your social network of choice:
  - LinkedIn [#tinytapeout](https://www.linkedin.com/search/results/content/?keywords=%23tinytapeout) [@TinyTapeout](https://www.linkedin.com/company/100708654/)
  - Mastodon [#tinytapeout](https://chaos.social/tags/tinytapeout) [@matthewvenn](https://chaos.social/@matthewvenn)
  - X (formerly Twitter) [#tinytapeout](https://twitter.com/hashtag/tinytapeout) [@tinytapeout](https://twitter.com/tinytapeout)
  - Bluesky [@tinytapeout.com](https://bsky.app/profile/tinytapeout.com)
