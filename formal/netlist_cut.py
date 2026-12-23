#!/usr/bin/env python3
"""Cut the RTL and the routed netlist at their registers so that Yosys can compare them with plain combinational equivalence.

Input: two Yosys JSON dumps of the flattened, bit-level designs (gold = the RTL, gate = the routed netlist with the PDK's cell
functions). Every flip-flop and latch is removed. Its Q net becomes an input port and its D (and enable and reset) net becomes an
output port, both named after the register, so the two designs get the same ports. A register of the RTL is matched to one of the
netlist by any public net name they share (a net has several names after flattening, and the two flows pick different ones). The
SRAM macro is cut the same way: its output pins are inputs and its input pins are outputs. The result is written as one JSON file
with two modules, `gold` and `gate`, for `read_json` and the miter.

What this script checks itself (any failure exits with an error and the proof does not run):
  * every register of the netlist has an RTL partner (the allowlist ALLOW_GATE_ONLY below is empty);
  * every register of the RTL has a netlist partner, except the registers matching ALLOW_GOLD_ONLY, which are replaced by 0;
  * for every matched pair: flop or latch, the same clock edge (traced through the clock tree to `clk`), the same kind of reset
    (none, or asynchronous) and the same reset value (0 or 1), and the same enable structure;
  * the SRAM macro: one instance on each side, the same pins, the same width on every pin.
What it leaves to the SAT proof: the D input, the asserted reset signal (reset pin xor its polarity), the latch enable (xor its
polarity) and every SRAM input pin are output ports compared as logic; flop Q and SRAM output pins are shared free inputs.

Usage: netlist_cut.py gold.json gate.json out.json
"""
import json
import re
import sys

TOP = "tt_um_protocol_emulator"
MACRO = "RM_IHPSG13_1P_256x16_c2_bm_bist"
SEQ = ("$_DFF", "$_DLATCH", "$_SDFF", "$_ALDFF", "$_SR_")

# Registers of the netlist that need no partner in the RTL. Clock-tree buffers, hold-fix delay cells, antenna diodes, tie cells and
# fill are not registers. Nothing needs to be listed (checked on the CI netlist: zero unmatched), so a netlist register without an
# RTL partner fails the run. A pattern here is matched against every public net name of the register's output.
ALLOW_GATE_ONLY = []

# Registers of the RTL that synthesis removed. `core.rxc[g][4]` is the top bit of each thread's receive bit counter: the counter
# counts 0 to 15 and wraps, so the bit is 0 forever. Such a register is replaced by the constant 0 it was removed as, and its
# next-state logic is compared with a constant 0 (the inductive step: if it is 0 now it is 0 next, for every input). Any other RTL
# register without a partner fails the run.
ALLOW_GOLD_ONLY = re.compile(r"core\.rxc\[[0-3]\]\[4\]")

_FLOP = re.compile(r"\$_(S?DFF)(CE|E)?_([NP])(?:([NP])([01]))?(?:([NP]))?_")
_LATCH = re.compile(r"\$_DLATCH_([NP])(?:([NP])([01]))?_")


def load(path):
    m = json.load(open(path))["modules"]
    return m[TOP], m


def names_of(mod):
    """bit id -> set of scalar public names"""
    out = {}
    for name, nn in mod["netnames"].items():
        if nn.get("hide_name"):
            continue
        bits = nn["bits"]
        for i, b in enumerate(bits):
            if isinstance(b, int):
                out.setdefault(b, set()).add(name if len(bits) == 1 else f"{name}[{i}]")
    return out


def regs(mod):
    return {n: c for n, c in mod["cells"].items() if c["type"].startswith(SEQ)}


def drivers(mod):
    """bit -> cell for every simple gate of the module"""
    return {c["connections"]["Y"][0]: c for c in mod["cells"].values()
            if c["type"] in ("$_NOT_", "$_BUF_", "$_AND_", "$_ANDNOT_", "$_OR_", "$_ORNOT_", "$_NAND_", "$_NOR_")}


def resolve(drv, b, depth=0):
    """the constant ('0' or '1') a bit is tied to through simple gates, else None (Yosys does not always fold a tied-off reset pin)"""
    if isinstance(b, str):
        return b if b in ("0", "1") else None
    c = drv.get(b)
    if c is None or depth > 8:
        return None
    t, con = c["type"], c["connections"]
    a = resolve(drv, con["A"][0], depth + 1)
    x = resolve(drv, con["B"][0], depth + 1) if "B" in con else None
    if t == "$_BUF_":
        return a
    if t == "$_NOT_":
        return None if a is None else str(1 - int(a))
    if t == "$_ANDNOT_":
        x = None if x is None else str(1 - int(x))
    if t == "$_ORNOT_":
        x = None if x is None else str(1 - int(x))
    if t in ("$_AND_", "$_ANDNOT_", "$_NAND_"):
        r = "0" if "0" in (a, x) else "1" if (a, x) == ("1", "1") else None
        return r if t != "$_NAND_" or r is None else str(1 - int(r))
    if t in ("$_OR_", "$_ORNOT_", "$_NOR_"):
        r = "1" if "1" in (a, x) else "0" if (a, x) == ("0", "0") else None
        return r if t != "$_NOR_" or r is None else str(1 - int(r))
    return None


def classify(cell, drv):
    """The register type as a description that does not depend on how Yosys writes polarities:
    kind 'flop' or 'latch'; clk = 'P' or 'N' (clock edge or enable level); rst = None or (how, polarity, value);
    en = None or polarity; fam = the cell family (DFF, SDFF, DLATCH, ...). Types this script does not model are an error."""
    t = cell["type"]
    m = _LATCH.fullmatch(t)
    if m:
        pol, rp, rv = m.groups()
        return dict(kind="latch", fam="DLATCH", clk=pol, rst=("async", rp, int(rv)) if rp else None, en=None, rstpin="R")
    m = _FLOP.fullmatch(t)
    if m:
        fam, ce, cp, rp, rv, ep = m.groups()
        if bool(ce) != bool(ep):
            sys.exit(f"cannot interpret register type {t}")
        how = "sync" if fam == "SDFF" else "async"
        return dict(kind="flop", fam=fam + (ce or ""), clk=cp, rst=(how, rp, int(rv)) if rp else None, en=ep, rstpin="R")
    m = re.fullmatch(r"\$_DFFSR_([NP])([NP])([NP])_", t)
    if m:       # set and reset pins: a pin tied to its inactive level is no pin (the PDK's set/reset flop with one of them unused)
        cp, sp, rp = m.groups()
        live = [(pin, pol, val) for pin, pol, val in (("S", sp, 1), ("R", rp, 0))
                if resolve(drv, cell["connections"][pin][0]) != ("0" if pol == "P" else "1")]
        if len(live) > 1:
            sys.exit(f"UNSUPPORTED register type {t} with both set and reset in use")
        return dict(kind="flop", fam="DFF", clk=cp, rst=("async", live[0][1], live[0][2]) if live else None, en=None,
                    rstpin=live[0][0] if live else None)
    sys.exit(f"UNSUPPORTED register type {t} (modelled: $_DFF_*, $_DFFE_*, $_SDFF*_, $_DLATCH_*)")


def main():
    gold, gold_mods = load(sys.argv[1])
    gate, _ = load(sys.argv[2])
    gnames, tnames = names_of(gold), names_of(gate)
    greg, treg = regs(gold), regs(gate)
    gdrv, tdrv = drivers(gold), drivers(gate)
    gcls = {cn: classify(c, gdrv) for cn, c in greg.items()}
    tcls = {cn: classify(c, tdrv) for cn, c in treg.items()}
    fail = []

    # ---- match registers one to one by name
    by_name = {}
    for cn, c in treg.items():
        for nm in tnames.get(c["connections"]["Q"][0], ()):
            by_name.setdefault(nm, cn)
    gmatch, tmatch, count = {}, {}, {}
    unmatched_gold = []
    for cn, c in greg.items():
        q = c["connections"]["Q"][0]
        hit = next((by_name[nm] for nm in sorted(gnames.get(q, ())) if nm in by_name), None)
        if hit is None:
            unmatched_gold.append((cn, sorted(gnames.get(q, ()))))
            continue
        # the register name is the netlist register's canonical name: smallest of its names, so that every copy agrees
        rname = min(tnames[treg[hit]["connections"]["Q"][0]])
        k = count.get(hit, 0)
        count[hit] = k + 1
        gmatch[cn] = (rname, k)
        tmatch.setdefault(hit, (rname, 0))
    unmatched_gate = [cn for cn in treg if cn not in tmatch]
    print(f"registers: gold {len(greg)}, gate {len(treg)}, matched gold {len(gmatch)}, matched gate {len(tmatch)}")
    print(f"  merged by synthesis (gold registers sharing a gate register): {sum(v - 1 for v in count.values())}")

    # ---- unmatched registers
    bad = [(cn, nm) for cn, nm in unmatched_gold if not any(ALLOW_GOLD_ONLY.fullmatch(n) for n in nm)]
    allowed_gold = [(cn, nm) for cn, nm in unmatched_gold if (cn, nm) not in bad]
    print(f"  RTL registers without a netlist partner, replaced by 0 (allowed: core.rxc[g][4]): {len(allowed_gold)}")
    for cn, nm in allowed_gold:
        print(f"      {cn}")
    for cn, nm in bad:
        print(f"  UNMATCHED RTL REGISTER (not allowed): {cn} {nm[:3]}")
        fail.append("an RTL register has no partner in the netlist")
    for cn, nm in allowed_gold:      # the replacement by 0 is only sound for a plain flop whose reset is in its D logic
        if gcls[cn]["rst"] is not None or gcls[cn]["kind"] != "flop":
            fail.append(f"{cn}: removed register is not a plain flop")
    bad = [cn for cn in unmatched_gate if not any(re.fullmatch(p, n) for p in ALLOW_GATE_ONLY for n in tnames.get(treg[cn]["connections"]["Q"][0], ()))]
    print(f"  netlist registers without an RTL partner: {len(bad)} (allowlist: {len(ALLOW_GATE_ONLY)} patterns)")
    for cn in bad:
        print(f"  UNMATCHED NETLIST REGISTER: {cn} {sorted(tnames.get(treg[cn]['connections']['Q'][0], ()))[:3]} {treg[cn]['type']}")
        fail.append("a netlist register has no partner in the RTL")
    allowed_gate = [cn for cn in unmatched_gate if cn not in bad]

    # ---- the clock of every matched flop must be the same edge of the same clock: the cut ignores the C pins, so check them here
    def clock_edges(mod, cells_of_regs):
        clk = mod["ports"]["clk"]["bits"][0]
        drv = {}
        for n, c in mod["cells"].items():
            if c["type"] in ("$_NOT_", "$_BUF_"):
                drv[c["connections"]["Y"][0]] = (c["type"], c["connections"]["A"][0])
        res = {}
        for cn, c in cells_of_regs.items():
            pin = "C" if "C" in c["connections"] else "E"
            b, inv = c["connections"][pin][0], 0
            while b != clk and b in drv:
                t, b = drv[b]
                inv ^= t == "$_NOT_"
            res[cn] = (b == clk, inv)
        return res
    ge, te = clock_edges(gold, greg), clock_edges(gate, treg)
    tby = {min(tnames[treg[cn]["connections"]["Q"][0]]): cn for cn in treg}
    stats = dict(clock=0, kind=0, rstkind=0, rstval=0, family=0)
    nflop = nrst = 0
    for cn, (rname, k) in gmatch.items():
        tc = tby[rname]
        g, t = gcls[cn], tcls[tc]
        if g["kind"] != t["kind"]:
            stats["kind"] += 1
            print("  KIND MISMATCH (flop against latch)", rname, greg[cn]["type"], treg[tc]["type"])
            continue
        if g["kind"] == "flop":
            nflop += 1
            gpol, tpol = (g["clk"] == "N") ^ ge[cn][1], (t["clk"] == "N") ^ te[tc][1]
            if not (ge[cn][0] and te[tc][0]) or gpol != tpol:
                stats["clock"] += 1
                print("  CLOCK MISMATCH", rname, ge[cn], te[tc], greg[cn]["type"], treg[tc]["type"])
        # a latch's enable is data: its asserted level is compared as logic below
        if (g["rst"] is None) != (t["rst"] is None) or (g["rst"] and g["rst"][0] != t["rst"][0]):
            stats["rstkind"] += 1
            print("  RESET KIND MISMATCH", rname, "RTL:", g["rst"], greg[cn]["type"], "netlist:", t["rst"], treg[tc]["type"])
        elif g["rst"]:
            nrst += 1
            if g["rst"][2] != t["rst"][2]:
                stats["rstval"] += 1
                print("  RESET VALUE MISMATCH", rname, "RTL resets to", g["rst"][2], "netlist resets to", t["rst"][2])
        if (g["en"] is None) != (t["en"] is None) or g["fam"] != t["fam"]:
            stats["family"] += 1
            print("  REGISTER FAMILY MISMATCH", rname, greg[cn]["type"], treg[tc]["type"])
    print(f"  checked for all {len(gmatch)} matched registers ({nflop} flops, {len(gmatch) - nflop} latches): flop or latch, clock edge,"
          f" reset kind (none or asynchronous), reset value ({nrst} registers have an asynchronous reset), enable structure")
    print(f"  mismatches: {stats}")
    if any(stats.values()):
        fail.append("matched registers differ in " + ", ".join(k for k, v in stats.items() if v))

    # ---- the SRAM macro: one instance each, same pins and widths; direction from the macro's declaration in the RTL
    gm_cells = [c for c in gold["cells"].values() if c["type"] == MACRO]
    tm_cells = [c for c in gate["cells"].values() if c["type"] == MACRO]
    pins_dir = {}
    if len(gm_cells) != 1 or len(tm_cells) != 1:
        fail.append(f"expected one SRAM macro on each side, found {len(gm_cells)} and {len(tm_cells)}")
    else:
        pins_dir = {p: d["direction"] for p, d in gold_mods[MACRO]["ports"].items()}
        gp, tp = gm_cells[0]["connections"], tm_cells[0]["connections"]
        if set(gp) != set(tp) or set(gp) != set(pins_dir) or any(len(gp[p]) != len(tp[p]) for p in gp):
            fail.append("the SRAM macro has different pins or pin widths in the RTL and the netlist")
            print("  SRAM PIN MISMATCH", sorted(set(gp) ^ set(tp)), sorted(set(gp) ^ set(pins_dir)))
        else:
            n_in = sum(len(b) for p, b in gp.items() if pins_dir[p] == "input")
            n_out = sum(len(b) for p, b in gp.items() if pins_dir[p] == "output")
            print(f"  SRAM macro {MACRO}: {n_in} input pin bits compared as outputs of the cut, {n_out} output pin bits shared as free inputs")
    if fail:
        for f in sorted(set(fail)):
            print("FAIL:", f)
        sys.exit("netlist_cut.py: " + "; ".join(sorted(set(fail))))

    # ---- build the two cut modules
    nxt = [10 ** 9]

    def asserted(cells, bit, pol, tag):
        """the net that is 1 when a pin with polarity pol (P: high active, N: low active) is active"""
        if pol == "P":
            return bit
        if bit in ("0", "1", "x"):
            return {"0": "1", "1": "0", "x": "x"}[bit]
        nxt[0] += 1
        cells[f"$cut_not${tag}"] = {"type": "$_NOT_", "parameters": {}, "attributes": {}, "port_directions": {"A": "input", "Y": "output"},
                                    "connections": {"A": [bit], "Y": [nxt[0]]}}
        return nxt[0]

    def reg_ports(cells, ports, cell, cls, rname, k):
        con = cell["connections"]
        ports[f"d{k}:{rname}"] = {"direction": "output", "bits": con["D"]}
        if cls["rst"] is not None:     # the asserted level of the reset
            ports[f"r{k}:{rname}"] = {"direction": "output", "bits": [asserted(cells, con[cls["rstpin"]][0], cls["rst"][1], f"r{k}:{rname}")]}
        if cls["kind"] == "latch":     # the asserted level of the enable
            ports[f"e{k}:{rname}"] = {"direction": "output", "bits": [asserted(cells, con["E"][0], cls["clk"], f"e{k}:{rname}")]}

    out = {"creator": "netlist_cut.py", "modules": {}}
    for label, mod in (("gold", gold), ("gate", gate)):
        cells = dict(mod["cells"])
        ports = {n: dict(p) for n, p in mod["ports"].items()}
        if label == "gate":      # each register once, and its D copied once per gold register that was merged into it
            for cn, (rname, _) in tmatch.items():
                c = cells.pop(cn)
                ports["q:" + rname] = {"direction": "input", "bits": c["connections"]["Q"]}
                for k in range(count.get(cn, 1)):
                    reg_ports(cells, ports, c, tcls[cn], rname, k)
            for cn in allowed_gate:
                c = cells.pop(cn)
                ports["q:gate_only:" + cn] = {"direction": "input", "bits": c["connections"]["Q"]}
        else:
            for cn, (rname, k) in gmatch.items():
                c = cells.pop(cn)
                # a merged copy (k > 0): its Q is the same value as the first copy, so it is a second input with the same name
                ports[("q:" if k == 0 else f"q{k}:") + rname] = {"direction": "input", "bits": c["connections"]["Q"]}
                reg_ports(cells, ports, c, gcls[cn], rname, k)
            for cn, _ in allowed_gold:   # replaced by the constant 0 it was removed as; its next-state logic must be 0 (see ALLOW_GOLD_ONLY)
                c = cells.pop(cn)
                cells[cn + "$const0"] = {"type": "$_BUF_", "parameters": {}, "attributes": {}, "port_directions": {"A": "input", "Y": "output"},
                                         "connections": {"A": ["0"], "Y": c["connections"]["Q"]}}
                ports[f"d0:gold_only:{cn}"] = {"direction": "output", "bits": c["connections"]["D"]}
        for cn in [n for n, c in cells.items() if c["type"] == MACRO]:    # the SRAM macro: its inputs are compared, its outputs are shared
            c = cells.pop(cn)
            for pin, bits in c["connections"].items():
                for i, b in enumerate(bits):
                    ports[f"m:{pin}[{i}]"] = {"direction": "output" if pins_dir[pin] == "input" else "input", "bits": [b]}
        out["modules"][label] = {"attributes": {}, "ports": ports, "cells": cells, "netnames": {}}

    # both modules get the union of the ports, so that the miter can pair them: an input only one side has is free on the other
    # side (unused); an output only one side has is compared with a constant 0 on the other side
    mods = out["modules"]
    allin = {n for m in mods.values() for n, q in m["ports"].items() if q["direction"] == "input"}
    allout = {n for m in mods.values() for n, q in m["ports"].items() if q["direction"] == "output"}
    nb = 10 ** 8
    for m in mods.values():
        for n in sorted(allin - set(m["ports"])):
            m["ports"][n] = {"direction": "input", "bits": [nb]}
            nb += 1
        for n in sorted(allout - set(m["ports"])):
            m["ports"][n] = {"direction": "output", "bits": ["0"]}
    # report what the proof treats as don't care: undefined (x) bits of the RTL that reach the compared logic
    xin = sum(1 for c in mods["gold"]["cells"].values() for p, b in c["connections"].items()
              if c["port_directions"].get(p) == "input" and "x" in b)
    xout = sum(1 for q in mods["gold"]["ports"].values() if q["direction"] == "output" for b in q["bits"] if b == "x")
    xgate = sum(1 for c in mods["gate"]["cells"].values() for p, b in c["connections"].items() if "x" in b)
    print(f"  undefined (x) bits in the RTL logic: {xin} cell input pins, {xout} compared output bits; in the netlist: {xgate} pins")
    json.dump(out, open(sys.argv[3], "w"))
    print("wrote", sys.argv[3])


if __name__ == "__main__":
    main()
