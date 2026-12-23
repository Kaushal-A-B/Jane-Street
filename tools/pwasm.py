#!/usr/bin/env python3
"""Assembler for the Pinwheel protocol processor.

Usage:  pwasm.py prog.pws [-D NAME=VALUE ...] [-o prog.hex]
        pwasm.py prog.pws [-D ...] --check [--tick N] [--thread T] [--entry X] [--host-traffic [K]] [--cert cert.json] [-o prog.hex]

--check runs the static timing certifier (pwcheck.py) on the assembled program and refuses to
write the output unless every deadline is proven; see docs/timing-check.md.

Syntax
    label:                  defines a label
    .equ NAME, expr         defines a constant
    ; comment
    mnemonic operands       see ISA.md

Expressions may use + - * | & << >> ~, numbers (0x, 0b), labels, constants and
the helpers lo(x) and hi(x).
"""

import re
import sys

OPS = {
    "halt": 1, "ret": 2, "sync": 3, "ldi": 4, "ldh": 5, "addi": 6, "andi": 7,
    "ori": 8, "xori": 9, "mov": 10, "add": 11, "sub": 12, "and": 13, "or": 14,
    "xor": 15, "shli": 16, "shri": 17, "tz": 18, "tbit": 19, "teq": 20,
    "tltu": 21, "teqi": 22, "tpin": 23, "jmp": 24, "bt": 25, "bf": 26,
    "call": 27, "djnz": 28, "wpin": 29, "csrr": 30, "csrw": 31, "nop": 0,
}

CSRS = {
    "STEPL": 0, "STEPH": 1, "INIT": 2, "TCFG": 3, "TSTAT": 4, "TID": 5,
    "MBXI": 6, "MBXO": 7, "MBXS": 8, "PINS": 9, "SMP": 10, "POUT": 11,
    "POE": 12, "TOUT": 13, "TOE": 14, "TXD": 15, "TXN": 16, "TXCFG": 17,
    "RXCFG": 18, "RXD": 19, "SUS": 20, "CRCPL": 21, "CRCPH": 22, "CRCSL": 23,
    "CRCSH": 24, "CRCN": 25, "CRCIN": 26, "SCFG": 27, "DADDR": 28, "DATA": 29, "DATAN": 30, "DADDR": 28, "DATA": 29, "DATAN": 30,
}

# TCFG bit fields, for readability in programs
TCFG = {"T_RISE": 0x10, "T_FALL": 0x20, "T_RUN": 0x40, "T_RSRUN": 0x80}

RRR = {"mov", "add", "sub", "and", "or", "xor", "teq", "tltu"}
RI8 = {"ldi", "ldh", "addi", "andi", "ori", "xori", "teqi"}
RI4 = {"shli", "shri", "tbit"}
BRANCH = {"jmp", "bt", "bf", "call"}
NOARG = {"nop", "halt", "ret", "sync"}


MEM_WORDS = 160


class AsmError(Exception):
    pass


def reg(tok, line):
    m = re.fullmatch(r"r([0-7])", tok.strip().lower())
    if not m:
        raise AsmError(f"{line}: bad register '{tok}'")
    return int(m.group(1))


def split_ops(text):
    return [t.strip() for t in text.split(",")] if text.strip() else []


def assemble(src, defs=None, base=0, info=None):
    """Assemble src. Returns (words, symbols).

    If info is a dict it is filled with "lines" (the source line of every word) and
    "labels" (label name -> address, constants excluded), for tools that report
    locations. The result is the same with or without it."""
    syms = {}
    labels = {}
    syms.update(CSRS)
    syms.update(TCFG)
    if defs:
        syms.update(defs)

    def ev(expr, line):
        env = {"__builtins__": {}}
        env.update(syms)
        env["lo"] = lambda x: x & 0xFF
        env["hi"] = lambda x: (x >> 8) & 0xFF
        try:
            return int(eval(expr.strip(), env))
        except Exception as e:
            raise AsmError(f"{line}: cannot evaluate '{expr}': {e}")

    # pass 1: strip, collect labels and constants, size instructions
    items = []
    addr = base
    for n, raw in enumerate(src.splitlines(), 1):
        text = re.split(r"[;#]", raw, maxsplit=1)[0].strip()
        while True:
            m = re.match(r"([A-Za-z_]\w*)\s*:\s*(.*)", text)
            if not m:
                break
            syms[m.group(1)] = addr
            labels[m.group(1)] = addr
            text = m.group(2).strip()
        if not text:
            continue
        if text.startswith(".equ"):
            name, expr = text[4:].split(",", 1)
            syms[name.strip()] = ev(expr, n)
            continue
        parts = text.split(None, 1)
        mn = parts[0].lower()
        args = split_ops(parts[1]) if len(parts) > 1 else []
        size = 2 if mn == "li" else 1
        items.append((n, addr, mn, args))
        addr += size
    if addr > MEM_WORDS:
        raise AsmError(f"program ends at word {addr}, memory holds {MEM_WORDS}")

    # pass 2: encode
    words = []
    lines = []
    for n, a, mn, args in items:
        line = f"line {n}"
        before = len(words)

        def need(k):
            if len(args) != k:
                raise AsmError(f"{line}: '{mn}' takes {k} operand(s)")

        if mn == "li":
            need(2)
            rd = reg(args[0], line)
            v = ev(args[1], line)
            if not -32768 <= v <= 0xFFFF:
                raise AsmError(f"{line}: value {v} does not fit 16 bits")
            v &= 0xFFFF
            words.append((OPS["ldi"] << 11) | (rd << 8) | (v & 0xFF))
            words.append((OPS["ldh"] << 11) | (rd << 8) | (v >> 8))
            lines += [n] * (len(words) - before)
            continue
        if mn not in OPS:
            raise AsmError(f"{line}: unknown instruction '{mn}'")
        op = OPS[mn]
        if mn in NOARG:
            need(0)
            w = op << 11
        elif mn in RRR:
            need(2)
            w = (op << 11) | (reg(args[0], line) << 8) | (reg(args[1], line) << 5)
        elif mn in RI8:
            need(2)
            v = ev(args[1], line)
            if not -128 <= v <= 255:
                raise AsmError(f"{line}: immediate {v} out of range")
            w = (op << 11) | (reg(args[0], line) << 8) | (v & 0xFF)
        elif mn in RI4:
            need(2)
            v = ev(args[1], line)
            if not 0 <= v <= 15:
                raise AsmError(f"{line}: shift/bit {v} out of range 0..15")
            w = (op << 11) | (reg(args[0], line) << 8) | v
        elif mn == "tz":
            need(1)
            w = (op << 11) | (reg(args[0], line) << 8)
        elif mn in BRANCH:
            need(1)
            w = (op << 11) | (ev(args[0], line) & 0xFF)
        elif mn == "djnz":
            need(2)
            w = (op << 11) | (reg(args[0], line) << 8) | (ev(args[1], line) & 0xFF)
        elif mn in ("tpin", "wpin"):
            need(2)
            pin, lvl = ev(args[0], line), ev(args[1], line)
            if not (0 <= pin <= 15 and lvl in (0, 1)):
                raise AsmError(f"{line}: pin 0..15 and level 0/1 expected")
            w = (op << 11) | (lvl << 4) | pin
        elif mn in ("csrr", "csrw"):
            need(2)
            c = ev(args[1], line)
            if not 0 <= c <= 31:
                raise AsmError(f"{line}: bad CSR {c}")
            w = (op << 11) | (reg(args[0], line) << 8) | c
        else:
            raise AsmError(f"{line}: unhandled '{mn}'")
        words.append(w)
        lines += [n] * (len(words) - before)
    if info is not None:
        info["lines"] = lines
        info["labels"] = labels
    return words, syms


def main(argv):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("-D", action="append", default=[])
    ap.add_argument("-o")
    ap.add_argument("--check", action="store_true", help="certify the timing with pwcheck before writing")
    ap.add_argument("--tick", type=float, help="with --check: minimum tick spacing in clocks")
    ap.add_argument("--thread", type=int, help="with --check: thread the program runs on")
    ap.add_argument("--entry", help="with --check: entry label or address")
    ap.add_argument("--cert", help="with --check: write the JSON certificate here")
    ap.add_argument("--host-traffic", nargs="?", const=1, default=0, type=int, metavar="K",
                    help="with --check: budget K (default 1) slots of 4 clocks per sync interval for host "
                         "RAMW/RAMR/WRI commands, which take a slot from a thread (docs/timing-check.md)")
    a = ap.parse_args(argv)
    defs = {}
    for d in a.D:
        k, v = d.split("=", 1)
        defs[k] = int(v, 0)
    try:
        words, _ = assemble(open(a.source).read(), defs)
    except AsmError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if a.check:
        import pwcheck
        res = pwcheck.check_source(open(a.source).read(), defs, a.thread, a.tick, a.entry, 0, a.source,
                                  a.host_traffic)
        print(pwcheck.render(res), file=sys.stderr)
        if a.cert:
            import json
            with open(a.cert, "w") as f:
                json.dump(pwcheck.certificate([res]), f, indent=1)
                f.write("\n")
        if not res["certified"]:
            print("error: timing not proven, output not written", file=sys.stderr)
            return 1
    out = "\n".join(f"{w:04x}" for w in words) + "\n"
    if a.o:
        open(a.o, "w").write(out)
    else:
        sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
