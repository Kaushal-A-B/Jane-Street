# Try it yourself: the held-out test with a human instead of a language model

The held-out round ([blind/HELDOUT.md](../blind/HELDOUT.md)) was done by language models of the same family that helped build the project, from a manual that the
project's authors wrote. That is the weak point of that evidence and no amount of further simulation fixes it: it needs a person who was not part of the project. This kit is
what that person gets, and it takes an afternoon.

```
SIGROK_PREFIX=/path/to/sigrok blind/make_heldout_sandbox.sh PROTOCOL /tmp/sandbox   # PROTOCOL: any sigrok decoder id, e.g. one of the 85 in docs/sigrok_pool.txt
```

The sandbox holds only what an outsider would have: the instruction-set manual (`docs/isa.md`), the chip overview, the assembler (`tools/pwasm.py`), the cycle-exact model
(`tools/pwsim.py`), the static timing checker, a bench that has sigrok decode the pins (`blind/harness.py`), the generic example programs, and the source of the sigrok decoder for
the protocol. It does not hold the RTL, the tests, or our firmware for that protocol. The task: make sigrok decode the chip's pins as the protocol's frames. Then:

```
python3 tools/pwasm.py work/firmware.pws --check --tick N     # the timing certifier
```

Their `work/` directory (firmware and `check.py`) can then be dropped into `heldout/PROTOCOL/work/` and replayed on the RTL clock by clock (`blind/replay_heldout.sh PROTOCOL`)
and on the netlist of the submitted layout ([tools/gl_fast/README.md](../tools/gl_fast/README.md)).

The questions that matter, and which only a person can answer, are the ones the language-model rounds could not: is the manual enough to write the firmware without asking us,
where does it mislead, and is the instruction set a pleasant thing to program. If you do it, the useful output is a page of what was hard.

*Status: nobody outside the project has done this yet. The write-up says so.*
