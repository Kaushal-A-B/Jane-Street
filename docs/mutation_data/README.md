# Mutation campaign data

Raw results of the mutation campaigns described in `docs/mutation.md`, so that the numbers there can be checked.

| File | What it is |
|---|---|
| `campaign3.json` | one record per mutant of the third campaign (seed 3, 60 mutants): file, line, operator, the mutated line, `killed` / `survived` / `did_not_finish`, the first failing test, seconds |
| `campaign3.json.meta.json` | how it was run: command line, git commit, sha256 of `src/*.v`, memory cap, stage time limits, result of the control run of the unmodified design |
| `campaign3.log` | the console output of the run |
| `equiv/` | the Yosys equivalence checks of the survivors: one short log per checked mutant (the logs of killed mutants, e.g. `equiv/0.log`, were run to test the check itself and must say NOT-PROVEN; the logs of the survivors are the verdicts of the survivor table in `docs/mutation.md`), written by `equiv_batch.sh`; `summarize.py` prints the tables |
| `mutant_src.py` | writes the source files of one mutant (`mutant_src.py campaign3.json ID OUTDIR`) |
| `summarize.py`, `equiv_batch.sh`, `modeldiff.py` | the final tables from the result file; the equivalence check of several mutants; what a failed proof differs in |
| `prove_equiv.sh` | proves a mutant equal to, or fails to prove it equal to, the original RTL with Yosys |

The first two campaigns (40 mutants, seed 1; 30 mutants, seed 2) were run on earlier RTL with the first version of `tools/mutate.py`
(15 operators, a different candidate pool), and their raw records were not kept. They cannot be regenerated from a seed: the RTL and the
tool have changed since. Only their summaries in `docs/mutation.md` remain, and they are not auditable. The third campaign is the first
one whose raw data is archived.

## Reproducing the third campaign

RTL: git commit `9ed6333086bf0b56044b9bb2967bfadcbc146b14` (`src/` has no uncommitted change); sha256 of the sources it mutates and
of the others:

```
4d408f45b3ea0b80d4b836d14f244b4ce42f4cfe03ec099269c850e3eaec3933  src/project.v
91ff8e6a2d9c236338dbcc38f690686635f066f584e1de7cc6a7285c4feb5f23  src/pw_core.v
e69c80394cc31e57395460612f7c78b17fd74bc06e06670e675a45e2a2ba052d  src/pw_host.v
910b6db1c3d723844f99f97ff58f5d657d281e77203e31c71c735614d3c48c8f  src/pw_mem.v
1e12cae287db8f40f5ca60db2daf01b6d351dc78a16b659873ae8b826deec435  src/sram_bb.v
```

If `sha256sum src/*.v` differs, the seed draws other mutants (`--resume` refuses a file that does not belong to the draw).

Needs Icarus Verilog 12, cocotb 2.1 from `.venv`, the test requirements of `test/README.md` and `SIGROK_PREFIX` pointing at a sigrok
installation. The run is single-threaded; one mutant takes from a few seconds (killed by an early test) to about 17 minutes (survives
all five stages); the whole campaign takes hours. A simulation is capped at 3 GB of address space (`RLIMIT_AS`), also in the control
run.

```
# check the harness itself first (fake simulator, no RTL simulated)
tools/mutate.py --selftest

# the campaign; --full-control runs all five stages on the unmodified design first; --resume continues an interrupted run
tools/mutate.py --count 60 --seed 3 --jobs 1 --full-control \
    --out docs/mutation_data/campaign3.json --resume docs/mutation_data/campaign3.json

# the same draw without running it
tools/mutate.py --list --count 60 --seed 3
```

The control run on the unmodified design passed all five stages (53 tests) under the same cap before the first mutant was run
(`campaign3.log`). Result: 50 of 60 killed, 10 survived (ids 8, 16, 18, 19, 21, 29, 30, 35, 42, 47), 0 did not finish.

## Reproducing the equivalence checks

Needs Yosys 0.33 (`/usr/bin/yosys`) and Python 3. About three minutes and 1.5 GB per mutant.

```
docs/mutation_data/mutant_src.py docs/mutation_data/campaign3.json ID /tmp/mutID       # the mutant's src/ in /tmp/mutID/src
docs/mutation_data/prove_equiv.sh /tmp/mutID /tmp/workID                              # prints EQUIVALENT or NOT-PROVEN
```

`prove_equiv.sh` flattens the original and the mutant with the flow of `formal/netlist_equiv.sh`, matches the registers by name
(`formal/netlist_cut.py`), cuts them out and lets one SAT call decide whether every register input, output pin and SRAM input is the same
in both designs for every value of the inputs and of the register outputs. See the header of the script for the one option that
must not be used with this Yosys version (`-ignore_gold_x`), which made an early version of the check report a killed mutant as equivalent.
