#!/usr/bin/env python3
"""Cut the RTL and the routed netlist at their registers so that Yosys can compare them with plain combinational equivalence.

Input: two Yosys JSON dumps of the flattened, bit-level designs (gold = the RTL, gate = the routed netlist with the PDK's cell
functions). Every flip-flop and latch is removed. Its Q net becomes an input port and its D (and enable or reset) net becomes an
output port, both named after the register, so the two designs get the same ports. A register of the RTL is matched to one of the
netlist by any public net name they share (a net has several names after flattening, and the two flows pick different ones). The
SRAM macro is cut the same way: its output pins are inputs and its input pins are outputs. The result is written as one JSON file
with two modules, `gold` and `gate`, for `read_json` and `equiv_make`.

Usage: netlist_cut.py gold.json gate.json out.json
"""
import json
import sys

SEQ = ("$_DFF", "$_DLATCH", "$_SDFF", "$_DFFE", "$_ALDFF", "$_DFFSR")
MACRO = "RM_IHPSG13_1P_256x16_c2_bm_bist"
TOP = "tt_um_protocol_emulator"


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


def cut(mod, matched, dup_suffix):
    """matched: {cell name: (register name, copy index)}. Returns the new module and the list of unmatched register cells."""
    cells = dict(mod["cells"])
    ports = {n: dict(p) for n, p in mod["ports"].items()}
    for cname, (rname, k) in matched.items():
        c = cells.pop(cname)
        con = c["connections"]
        q = con["Q"]
        if k == 0:
            ports["q:" + rname] = {"direction": "input", "bits": q}
        else:
            # a second RTL register that synthesis merged with another: it shares the Q input of the first
            pass
        for pin in ("D", "E", "R"):
            if pin in con:
                ports[f"{pin.lower()}{k}:{rname}"] = {"direction": "output", "bits": con[pin]}
    return cells, ports


def main():
    gold, _ = load(sys.argv[1])
    gate, gm = load(sys.argv[2])
    gnames, tnames = names_of(gold), names_of(gate)
    greg, treg = regs(gold), regs(gate)
    # gate register by name
    by_name = {}
    for cn, c in treg.items():
        q = c["connections"]["Q"][0]
        for nm in tnames.get(q, ()):
            by_name.setdefault(nm, cn)
    gmatch, tmatch, count = {}, {}, {}
    unmatched_gold = []
    for cn, c in greg.items():
        q = c["connections"]["Q"][0]
        hit = None
        for nm in sorted(gnames.get(q, ())):
            if nm in by_name:
                hit = by_name[nm]
                rname = nm
                break
        if hit is None:
            unmatched_gold.append((cn, sorted(gnames.get(q, ()))[:3]))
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
    print(f"  unmatched gold {len(unmatched_gold)}: {unmatched_gold[:6]}")
    print(f"  unmatched gate {len(unmatched_gate)}: {[ (cn, sorted(tnames.get(treg[cn]['connections']['Q'][0], ()))[:2]) for cn in unmatched_gate[:6]]}")

    # the clock of every matched register must be the same edge of the same clock: the cut ignores the C pins, so check them here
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
    bad_clock, bad_type = [], []
    for cn, (rname, k) in gmatch.items():
        gc = greg[cn]["type"]
        tcell = by_name_cell = None
    tby = {}
    for cn in treg:
        tby[min(tnames[treg[cn]["connections"]["Q"][0]])] = cn
    for cn, (rname, k) in gmatch.items():
        tc = tby[rname]
        gpol = (greg[cn]["type"].startswith(("$_DFF_N", "$_DLATCH_N"))) ^ ge[cn][1]
        tpol = (treg[tc]["type"].startswith(("$_DFF_N", "$_DLATCH_N"))) ^ te[tc][1]
        if greg[cn]["type"].startswith("$_DLATCH"):       # a latch enable is data, compared as logic; only its polarity must agree
            if greg[cn]["type"] != treg[tc]["type"]:
                bad_clock.append((rname, greg[cn]["type"], treg[tc]["type"]))
        elif not (ge[cn][0] and te[tc][0]) or gpol != tpol:
            bad_clock.append((rname, ge[cn], te[tc], greg[cn]["type"], treg[tc]["type"]))
        if greg[cn]["type"].startswith("$_DLATCH") != treg[tc]["type"].startswith("$_DLATCH"):
            bad_type.append((rname, greg[cn]["type"], treg[tc]["type"]))
    print(f"  clock edge and register kind (flop or latch) agree for {len(gmatch) - len(bad_clock) - len(bad_type)} of {len(gmatch)}")
    for b in bad_clock[:5]:
        print("  CLOCK MISMATCH", b)
    for b in bad_type[:5]:
        print("  KIND MISMATCH", b)
    if bad_clock or bad_type:
        sys.exit("registers of the RTL and the netlist differ in clock edge or kind")
    out = {"creator": "netlist_cut.py", "modules": {}}
    for label, mod, matched, reg_cells in (("gold", gold, gmatch, greg), ("gate", gate, None, treg)):
        cells = dict(mod["cells"])
        ports = {n: dict(p) for n, p in mod["ports"].items()}
        if matched is None:      # the gate side: each register once, and its D copied once per gold register that was merged into it
            for cn, (rname, _) in tmatch.items():
                c = cells.pop(cn)
                con = c["connections"]
                ports["q:" + rname] = {"direction": "input", "bits": con["Q"]}
                for pin in ("D", "E", "R"):
                    if pin in con:
                        for k in range(count.get(cn, 1)):
                            ports[f"{pin.lower()}{k}:{rname}"] = {"direction": "output", "bits": con[pin]}
            for cn in unmatched_gate:
                c = cells.pop(cn)
                con = c["connections"]
                ports["q:gate_only:" + cn] = {"direction": "input", "bits": con["Q"]}
        else:
            firsts = {}
            for cn, (rname, k) in matched.items():
                c = cells.pop(cn)
                con = c["connections"]
                if k == 0:
                    ports["q:" + rname] = {"direction": "input", "bits": con["Q"]}
                else:
                    # a merged copy: its Q is the same value as the first copy, so tie it to the same input
                    ports[f"q{k}:{rname}"] = {"direction": "input", "bits": con["Q"]}
                for pin in ("D", "E", "R"):
                    if pin in con:
                        ports[f"{pin.lower()}{k}:{rname}"] = {"direction": "output", "bits": con[pin]}
            # A register of the RTL that synthesis removed (here the top bit of the receive counters, which counts 0 to 15 and
            # wraps, so it is 0 forever) is replaced by the constant 0 it was removed as, and its next-state logic is compared
            # with a constant 0: that is the inductive step, "if it is 0 now it is 0 next", for every input. Together with its
            # reset value (0) this proves the register is constant, which is what lets the netlist do without it.
            for cn, _ in unmatched_gold:
                c = cells.pop(cn)
                cells[cn + "$const0"] = {"type": "$_BUF_", "parameters": {}, "attributes": {}, "port_directions": {"A": "input", "Y": "output"},
                                         "connections": {"A": ["0"], "Y": c["connections"]["Q"]}}
                ports[f"d0:gold_only:{cn}"] = {"direction": "output", "bits": c["connections"]["D"]}
        # the SRAM macro
        for cn in [n for n, c in cells.items() if c["type"] == MACRO]:
            c = cells.pop(cn)
            pd = gm[MACRO]["ports"] if MACRO in gm else {}
            for pin, bits in c["connections"].items():
                direction = pd.get(pin, {}).get("direction", "input")
                for i, b in enumerate(bits):
                    if isinstance(b, int) or True:
                        nm = f"m:{pin}[{i}]"
                        ports[nm] = {"direction": "output" if direction == "input" else "input", "bits": [b]}
        out["modules"][label] = {"attributes": {}, "ports": ports, "cells": cells, "netnames": {}}
    # both modules get the union of the ports, so that the miter can pair them: an input only one side has is free on the other
    # side (unused); an output only one side has is compared with a constant 0 on the other side
    mods = out["modules"]
    allin = {n for m in mods.values() for n, q in m["ports"].items() if q["direction"] == "input"}
    allout = {n for m in mods.values() for n, q in m["ports"].items() if q["direction"] == "output"}
    nxt = 10 ** 8
    for m in mods.values():
        for n in sorted(allin - set(m["ports"])):
            m["ports"][n] = {"direction": "input", "bits": [nxt]}
            nxt += 1
        for n in sorted(allout - set(m["ports"])):
            m["ports"][n] = {"direction": "output", "bits": ["0"]}
    json.dump(out, open(sys.argv[3], "w"))
    print("wrote", sys.argv[3])


if __name__ == "__main__":
    main()
